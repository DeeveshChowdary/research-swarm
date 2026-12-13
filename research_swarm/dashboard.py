"""Local dashboard service backed by the SQLite experiment store."""

import json
import logging
import os
import re
import threading
import urllib.error
import urllib.request
import uuid
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.resources import files
from pathlib import Path, PurePosixPath
from urllib.parse import parse_qs, urlsplit

from . import algorithm_trial, campaign, demo, discovery, managed, objectives, provider_pool, remote_trial, tournament
from .config import load_config
from .gateways import credential_version, gateway_token, managed_session_credentials, set_gateway_token
from .inference import MODE
from .model import SUPERVISORS, SwarmError, artifact_path, canonical, digest, object_fields, require, string
from .orchestrator import Orchestrator
from .pool import ModelPool
from .runtime import capture_files, worker_capacity
from .store import Store
from .supervisors import auth_status
from .verify import manifest

LOG = logging.getLogger(__name__)
SUPERVISOR_NAMES = {"claude": "Claude Code", "codex": "Codex"}
STATIC = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/style.css": ("style.css", "text/css; charset=utf-8"),
    "/icon.png": ("icon.png", "image/png"),
    "/verification.js": ("verification.js", "text/javascript; charset=utf-8"),
    "/campaigns.js": ("campaigns.js", "text/javascript; charset=utf-8"),
}


class APIError(SwarmError):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status


def run_mode(config: dict) -> str:
    real_worker_count = sum("route" in worker for worker in config["workers"])
    real_supervisor_count = len(config["supervisors"])
    if real_worker_count == real_supervisor_count == 0:
        return "demo"
    if real_worker_count == len(config["workers"]) and real_supervisor_count == len(SUPERVISORS):
        return "live"
    return "mixed"


def supervisor(label: str, config: dict, *, for_run: bool) -> dict:
    settings = config.get("supervisors", {}).get(label)
    return {
        "id": label, "name": SUPERVISOR_NAMES[label], "role": "supervisor",
        "kind": "native" if settings or not for_run else "mock",
        "model": settings["model"] if settings else None,
        "configured": bool(settings),
        "auth": settings.get("auth", "api_key" if "key_env" in settings else "session") if settings else None,
        "credential_ready": bool(settings and os.environ.get(settings.get("key_env", ""))) if not for_run else None,
    }


def worker_description(worker: dict, gateways: dict | None = None) -> dict:
    gateway = (gateways or {}).get(worker.get("gateway"))
    return {
        "id": worker["id"], "name": worker["id"], "role": "worker",
        "kind": gateway["kind"] if gateway else "omniroute" if "route" in worker else "mock",
        "simulation": bool(gateway and gateway.get("simulation")),
        "model": worker.get("model", worker.get("route")), "route": worker.get("route"),
        "gateway": worker.get("gateway"), "provider": worker.get("provider"),
        "capabilities": worker["capabilities"], "enabled": worker.get("enabled", True),
        "priority": worker.get("priority", 0),
        "concurrency": worker.get("concurrency", 1), "cooldown_seconds": worker.get("cooldown_seconds", 30),
    }


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, request, fp, code, message, headers, url):
        return None


class Dashboard:
    def __init__(
        self, root: Path, config: dict | None = None, *, allow_paid: bool = False,
        catalog_url: str | None = None, demo_delay: float = 0.9, secrets=None, allow_subscription: bool = False,
        colab_python: Path | None = None, research_repo: Path | None = None, experiment_image: str | None = None,
    ):
        if config is not None:
            load_config(config, fixture=not config.get("supervisors"), allow_paid=True)
        if catalog_url:
            address = urlsplit(catalog_url)
            require(
                address.scheme in ("http", "https") and bool(address.hostname) and address.username is None
                and address.path == "/v1" and not address.query and not address.fragment,
                "Catalog URL must be an HTTP(S) endpoint ending in /v1",
            )
        self.root = root
        # Keep the WAL open while request and job threads open and close their
        # own connections. Concurrent last-close/first-open can stall SQLite's
        # Unix VFS on macOS when browsers poll the dashboard.
        self._store_anchor = Store(root)
        self.config = config
        self.allow_paid = allow_paid
        self.allow_subscription = allow_subscription
        self.colab_python = colab_python
        self.research_repo = research_repo
        self.experiment_image = experiment_image
        self.catalog_url = catalog_url
        self.demo_delay = demo_delay
        self.operations: dict[str, str] = {}
        self.lock = threading.Lock()
        self.pool = ThreadPoolExecutor(max_workers=3, thread_name_prefix="swarm-job")
        self.onboarding_pool = ThreadPoolExecutor(max_workers=6, thread_name_prefix="swarm-onboarding")
        self.trial = {}
        self.algorithm_experiment = {}
        self.discovery_experiment = {}
        self.managed = {"aihorde": remote_trial.GATEWAY, **{
            name: managed.settings(name) for name, policy in managed.SERVICES.items() if policy.get("anonymous")
        }}
        self.scanning = set()
        self.secrets = secrets
        self.secret_store_error = None
        if self.secrets:
            self._restore_credentials()

    @staticmethod
    def _gateway_secret(settings):
        return "gateway-" + digest([settings["kind"], settings["base_url"], settings.get("catalog_url"), settings["key_env"]])

    def _restore_credentials(self):
        available = {url: (token, version) for url, token, version in managed_session_credentials()}
        try:
            for name, policy in managed.SERVICES.items():
                if policy.get("anonymous"):
                    continue
                item = self.secrets.get(name)
                if item is None:
                    base = policy["url"]
                    for url, (token, version) in available.items():
                        match = re.fullmatch(re.escape(base).replace(r"\{account\}", r"([a-f0-9]{32})"), url)
                        if match:
                            item = {"account": match.group(1) if match.lastindex else "", "token": token, "version": version}
                            self.secrets.put(name, item)
                            break
                if item is not None:
                    setup = managed.settings(name, item["account"])
                    set_gateway_token(setup, item["token"], item["version"])
                    self.managed[name] = setup
            for setup in (self.config or {}).get("gateways", {}).values():
                if "key_env" not in setup:
                    continue
                name = self._gateway_secret(setup)
                item = self.secrets.get(name)
                if item is None and (version := credential_version(setup)):
                    item = {"token": gateway_token(setup), "version": version}
                    self.secrets.put(name, item)
                if item is not None:
                    set_gateway_token(setup, item["token"], item["version"])
        except (SwarmError, KeyError, TypeError):
            self.secret_store_error = "Keychain access failed. Unlock the login Keychain and restart the dashboard."

    def _save_secret(self, name, token, **metadata):
        version = uuid.uuid4().hex if token else None
        if self.secrets:
            self.secrets.put(name, {"version": version, "token": token, **metadata} if token else None)
        return version

    def close(self) -> None:
        try:
            self.onboarding_pool.shutdown()
            self.pool.shutdown()
            for settings in [*(self.config or {}).get("gateways", {}).values(), *self.managed.values()]:
                if "key_env" in settings:
                    set_gateway_token(settings, None)
        finally:
            self._store_anchor.close()

    def inspect_keyless(self) -> None:
        with self.lock:
            for name, settings in self.managed.items():
                self._queue_scan(name, settings)

    def _queue_scan(self, name, settings):
        if name not in self.scanning:
            self.scanning.add(name)
            self.onboarding_pool.submit(self._scan, name, settings)

    def _scan(self, name, settings):
        try:
            provider_pool.scan(self.root, name, settings)
        finally:
            with self.lock:
                self.scanning.discard(name)

    def onboarding(self, store: Store) -> dict:
        provider_rows = json.loads(files("research_swarm").joinpath("web", "provider-checklist.json").read_text(encoding="utf-8"))
        settings = (self.config or {}).get("gateways", {})
        with self.lock:
            trial = self.trial.copy()
            algorithm_experiment = self.algorithm_experiment.copy()
            discovery_experiment = self.discovery_experiment.copy()
            configured = self.managed.copy()
            scanning = sorted(self.scanning)
        observed = provider_pool.measured_view(store, configured, self._configured_ready_workers(store))
        return {
            "inference_mode": MODE, "limits": remote_trial.LIMITS, "host_capacity": worker_capacity(100),
            "providers": provider_rows, "managed": observed, "trial": trial, "scanning": scanning,
            "algorithm_experiment": algorithm_experiment,
            "discovery_experiment": discovery_experiment,
            "gateways": {name: {"kind": row["kind"], "credential_present": bool(gateway_token(row))}
                         for name, row in settings.items()},
            "connected_keys": [name for name, setup in configured.items() if credential_version(setup)],
            "credential_storage": ("unavailable" if self.secret_store_error else
                                   "keychain" if self.secrets else "session"),
            "credential_storage_error": self.secret_store_error,
        }

    def save_provider_key(self, store: Store, body: dict) -> dict:
        object_fields(body, {"provider", "credential"}, {"account", "confirm_free"}, "provider key")
        name, token, account = body["provider"], body["credential"], body.get("account", "")
        require(isinstance(name, str) and name in managed.SERVICES and not managed.SERVICES[name].get("anonymous"),
                "Choose an account-based provider with a supported free-only integration")
        require(isinstance(token, str) and len(token) <= 4096 and all(33 <= ord(char) <= 126 for char in token),
                "Provider key must be a token with no whitespace")
        require(isinstance(account, str), "Invalid account ID")
        with self.lock:
            if name in self.scanning:
                raise APIError(409, "Wait for this provider's current check before changing its key")
            old = self.managed.get(name)
            if token:
                require(body.get("confirm_free") is True, "Confirm the key belongs to an account without paid usage")
                setup = managed.settings(name, account)
                version = self._save_secret(name, token, account=account)
                if old:
                    set_gateway_token(old, None)
                set_gateway_token(setup, token, version)
                self.managed[name] = setup
                self._queue_scan(name, setup)
            else:
                self._save_secret(name, None)
                if old:
                    set_gateway_token(old, None)
                    self.managed.pop(name)
        return self.onboarding(store)

    def _managed_configuration(self, store, *, public=False, limit=10):
        with self.lock:
            configured = self.managed.copy()
        return provider_pool.configuration(store, configured, public=public, limit=limit)

    def save_credential(self, store: Store, body: dict) -> dict:
        object_fields(body, {"gateway", "credential"}, set(), "gateway credential")
        name, token = body["gateway"], body["credential"]
        settings = (self.config or {}).get("gateways", {})
        require(isinstance(name, str) and name in settings, "No such configured gateway")
        require(isinstance(token, str) and len(token) <= 4096 and all(33 <= ord(char) <= 126 for char in token),
                "Gateway credential must be a token with no whitespace")
        with self.lock:
            version = self._save_secret(self._gateway_secret(settings[name]), token or None)
            set_gateway_token(settings[name], token or None, version)
        catalog = store.setting("gateway_catalog") or {}
        catalog.pop(name, None)
        store.save_setting("gateway_catalog", catalog)
        return self.onboarding(store)

    def start_public_trial(self, body: dict) -> dict:
        object_fields(body, {"workers"}, set(), "public trial")
        limit = body["workers"]
        require(type(limit) is int and limit in remote_trial.LIMITS, "Choose 10, 25, 50 or 100 workers")
        with self.lock:
            if self.trial.get("state") == "benchmarking":
                raise APIError(409, "The public trial is already benchmarking")
            self.trial = {"state": "benchmarking"}
            self.onboarding_pool.submit(self._prepare_public_trial, limit)
        return {"state": "benchmarking"}

    def _prepare_public_trial(self, limit: int) -> None:
        try:
            with closing(Store(self.root)) as store:
                config = self._managed_configuration(store, public=True, limit=limit)
                distinct = {}
                for worker in config["workers"]:
                    if store.available_model_slots(worker):
                        distinct.setdefault(provider_pool.canonical_model(worker["model"]), worker)
                spec = remote_trial.spec(list(distinct.values())[:32])
                selected = list(distinct.values())[:32]
                config["workers"] = selected
                config["gateways"] = {worker["gateway"]: config["gateways"][worker["gateway"]] for worker in selected}
                run = Orchestrator(store).start(spec, config, fixture=True)
            self._queue(run, "execute")
            result = {"state": "queued", "id": run}
        except (SwarmError, OSError, ValueError) as exc:
            result = {"state": "failed", "error": str(exc)}
        except Exception:
            LOG.exception("Public hosted trial preparation failed")
            result = {"state": "failed", "error": "Public trial preparation failed"}
        with self.lock:
            self.trial = result

    def start_algorithm_experiment(self, body, *, run=True):
        object_fields(body, set(), {"workers"}, "algorithm experiment")
        limit = body.get("workers", 10)
        require(type(limit) is int and limit in remote_trial.LIMITS, "Choose 10, 25, 50 or 100 workers")
        with self.lock:
            if self.algorithm_experiment.get("state") == "benchmarking":
                raise APIError(409, "An algorithm benchmark is already in progress")
            self.algorithm_experiment = {"state": "benchmarking"}
            config = self.managed.copy()
            self.onboarding_pool.submit(self._algorithm_experiment, config, limit, run)
        return {"state": "benchmarking"}

    def _algorithm_experiment(self, settings, limit, run):
        def measure(group):
            _, gateway, workers = group
            with closing(Store(self.root)) as store:
                algorithm_trial.benchmark(store, gateway, workers[:3] if run else workers)

        try:
            with closing(Store(self.root)) as store:
                config = provider_pool.algorithm_configuration(store, settings, limit)
                groups = list(provider_pool.algorithm_candidates(store, settings))
                if run and len(config["gateways"]) >= 2:
                    # A previously qualified keyless pool must not starve newly
                    # connected accounts of their first coding probe.
                    groups = [group for group in groups
                              if "key_env" in group[1] and group[0] not in config["gateways"]]
                if groups:
                    with ThreadPoolExecutor(max_workers=max(1, min(len(groups), 10))) as workers:
                        list(workers.map(measure, groups))
                    config = provider_pool.algorithm_configuration(store, settings, limit)
                if run:
                    require(len(config["gateways"]) >= 2,
                            "Fewer than two free providers have available coding-qualified routes")
                    spec = algorithm_trial.spec(config["workers"])
                    run_id = Orchestrator(store).start(spec, config, fixture=True)
                    self._queue(run_id, "execute")
                    outcome = {"state": "queued", "id": run_id}
                else:
                    outcome = {"state": "benchmarked"}
        except (SwarmError, OSError, ValueError) as exc:
            outcome = {"state": "failed", "error": str(exc)}
        except Exception:
            LOG.exception("Algorithm experiment preparation failed")
            outcome = {"state": "failed", "error": "Algorithm experiment preparation failed"}
        with self.lock:
            self.algorithm_experiment = outcome

    def start_discovery(self, body):
        object_fields(body, set(), set(), "discovery acceptance")
        with self.lock:
            current = self.discovery_experiment
            if current.get("state") == "retrieving" or current.get("id") in self.operations:
                raise APIError(409, "A research discovery experiment is already in progress")
            self.discovery_experiment = {"state": "retrieving"}
            self.onboarding_pool.submit(self._prepare_discovery, self.managed.copy())
        return {"state": "retrieving"}

    def _prepare_discovery(self, settings):
        try:
            with closing(Store(self.root)) as store:
                run = discovery.start(store, settings)
            self._queue(run, "execute")
            outcome = {"state": "queued", "id": run}
        except (SwarmError, OSError, ValueError) as exc:
            outcome = {"state": "failed", "error": str(exc)}
        except Exception:
            LOG.exception("Discovery experiment preparation failed")
            outcome = {"state": "failed", "error": "Research discovery preparation failed"}
        with self.lock:
            self.discovery_experiment = outcome

    def _live_config(self, store: Store) -> dict:
        require(self.config is not None, "Start the dashboard with --config to connect live providers")
        override = store.setting("workers")
        return {**self.config, "workers": override if override is not None else self.config["workers"]}

    def _operation(self, run: str) -> str | None:
        with self.lock:
            return self.operations.get(run)

    def _queue(self, run: str, action: str, *, paced: bool = False, cost: bool = False, subscription: bool = False) -> None:
        with self.lock:
            if run in self.operations:
                raise APIError(409, "This run already has an operation in progress")
            self.operations[run] = action
            self.pool.submit(self._perform, run, action, paced, cost, subscription)

    def _perform(self, run: str, action: str, paced: bool, cost: bool, subscription: bool) -> None:
        try:
            with closing(Store(self.root)) as store:
                swarm = Orchestrator(store, demo_delay=self.demo_delay if paced else 0, colab_python=self.colab_python)
                try:
                    if action == "replay":
                        swarm.replay(run)
                    else:
                        swarm.resume(run, allow_paid=cost, allow_subscription=subscription)
                except (SwarmError, ValueError, OSError) as exc:
                    store.event(run, "operation_failed", {"action": action, "error": str(exc)[:1000]})
        except Exception:
            LOG.exception("Dashboard operation %s failed for %s", action, run)
        finally:
            with self.lock:
                self.operations.pop(run, None)

    def submit(self, store: Store, body: dict) -> dict:
        object_fields(body, {"objective", "mode"}, {"approve_cost", "approve_subscription", "workers"}, "submission")
        objective = string(body["objective"], "objective").strip()
        require(len(objective) <= 3000, "Objective exceeds 3,000 characters")
        mode = body["mode"]
        require(mode in ("demo", "hosted", "live"), "Choose demo, hosted or live mode")
        native = mode == "live"
        paid, subscription = False, False
        config = ({"workers": objectives.WORKERS} if mode == "demo" else
                  self._hosted_configuration(store) if mode == "hosted" else self._live_config(store))
        if "workers" in body:
            limit = body["workers"]
            require(type(limit) is int and limit in remote_trial.LIMITS, "Choose 10, 25, 50 or 100 workers")
            config = {**config, "parallelism": limit}
        if native:
            paid, subscription = self._native_authorization(body)
            require(self._ready(store, config), "Check the native logins and benchmark the pinned free workers first")
        if mode == "hosted":
            config = {**config, "supervisors": {}}
            require(self._has_objective_workers(config["workers"]),
                    "Benchmark a pinned free worker for each objective capability first")
        run = Orchestrator(store).start(objectives.spec(objective), config, fixture=not native, allow_paid=paid,
                                        allow_subscription=subscription)
        self._queue(run, "execute", paced=mode == "demo", cost=paid, subscription=subscription)
        return {"id": run}

    def submit_campaign(self, store: Store, body: dict) -> dict:
        object_fields(body, {"approve_subscription"}, {"colab", "objective", "seeds", "workers", "budget", "experiment"},
                      "campaign")
        require(self.allow_subscription and body["approve_subscription"] is True,
                "This campaign needs included-subscription authorization")
        require(type(body.get("colab", False)) is bool, "Colab opt-in must be boolean")
        require(not body.get("colab") or self.colab_python, "Start the server with an official Colab CLI interpreter")
        if "objective" in body:
            require(not body.get("colab"), "GPU allocation follows a separate research gate")
            require(type(body.get("experiment", False)) is bool, "Experiment opt-in must be boolean")
            require(not body.get("experiment") or self.experiment_image, "Configure a pinned verifier image first")
            run = tournament.start(store, string(body["objective"], "objective"), body.get("seeds", []),
                                   body.get("workers", 10), body.get("budget", 32), self.research_repo,
                                   self.experiment_image if body.get("experiment") else None)
        else:
            run = campaign.start(store, gpu=body.get("colab", False))
        self._queue(run, "execute", subscription=True)
        return {"id": run}

    def recover_campaigns(self):
        if not self.allow_subscription:
            return
        with closing(Store(self.root)) as store:
            for record in store.run_summaries():
                data = campaign.campaign(record)
                if (data and data["template"] == tournament.TEMPLATE and record["status"] in ("pending", "running")
                        and not store.is_active(record["id"]) and not self._operation(record["id"])):
                    self._queue(record["id"], "resume", subscription=True)

    def _native_authorization(self, body):
        subscription = self.allow_subscription and body.get("approve_subscription") is True
        paid = self.allow_paid and body.get("approve_cost") is True
        require(subscription or paid, "Native supervisors require explicit subscription or cost approval")
        return paid, subscription

    def action(self, store: Store, record: dict, action: str, body: dict) -> dict:
        object_fields(body, set(), {"approve_cost", "approve_subscription"} if action == "resume" else set(), "operation")
        run = record["id"]
        active = self._operation(run) or store.is_active(run)
        data = campaign.campaign(record)
        if action == "pause":
            require(data and data["template"] == tournament.TEMPLATE and active, "Select an active research tournament")
            store.save_setting("campaign-pause:" + run, True)
            store.event(run, "campaign_pause_requested", {"actor": {"id": "operator"}, "status": "pending"})
            return {"id": run, "operation": "pause"}
        if active:
            raise APIError(409, "This run already has an operation in progress")
        if data:
            require(data["origin"] == "observed", "Historical campaigns are read-only")
            if action == "resume":
                require(record["status"] != "succeeded", "This campaign is already complete")
                require(self.allow_subscription and body.get("approve_subscription") is True,
                        "Resume with included-subscription authorization")
                store.save_setting("campaign-pause:" + run, False)
                self._queue(run, action, subscription=True)
            else:
                require(record["status"] == "succeeded", "Only completed campaigns can be replayed")
                self._queue(run, action)
            return {"id": run, "operation": action}
        if action == "replay":
            require(record["status"] == "succeeded", "Only completed runs can be replayed")
            self._queue(run, action)
        else:
            require(record["status"] != "succeeded", "This run is already complete")
            require(store.execution_source(run, record["config"]) != "historical_local",
                    "The remote-only policy prevents resuming historical local runs")
            native = bool(record["config"]["supervisors"])
            paid, subscription = self._native_authorization(body) if native else (False, False)
            self._queue(run, action, paced=run_mode(record["config"]) == "demo", cost=paid, subscription=subscription)
        return {"id": run, "operation": action}

    def summary(self, store: Store, record: dict) -> dict:
        operation = self._operation(record["id"])
        status = record["status"]
        if status == "running" and not operation and not store.is_active(record["id"]):
            status = "interrupted"
        receipt = store.checkpoint(record["id"], "verification")
        evidence = store.checkpoint(record["id"], "scientific-result")
        mode = run_mode(record["config"])
        execution = store.execution_source(record["id"], record["config"])
        data = campaign.campaign(record)
        campaign_receipt = (campaign.checkpoint(store, record["id"], "select" if data["template"] == tournament.TEMPLATE
                          else "verify") if data else None)
        return {
            "id": record["id"], "objective": record["spec"]["objective"], "created": record["created"],
            "status": status, "mode": mode, "execution": execution, "operation": operation,
            "supervisor_usage": record["config"].get("supervisor_usage"),
            "scientific_verification": evidence,
            "verified": bool((receipt and receipt["passed"] and (not evidence or evidence["status"] == "verified"))
                             or (campaign_receipt and campaign_receipt["evidence"]["passed"])),
            "inference_mode": "historical_local" if execution == "historical_local" else MODE,
            "error": record["error"],
            "kind": "campaign" if data else "task",
        }

    def detail(self, store: Store, record: dict, after: int) -> dict:
        run = record["id"]
        summary = self.summary(store, record)
        status = Orchestrator(store).status(run)
        if campaign.campaign(record):
            events = list(store.events(run, after=after, limit=250))
            return {**status, **summary, "events": events, "cursor": events[-1]["seq"] if events else after,
                    "metrics": store.run_metrics(run)}
        plan = store.checkpoint(run, "plan") or {}
        planned = {task["id"]: task for task in plan.get("tasks", [])}
        events = list(store.events(run, after=after, limit=250))
        active_stages = set()
        last_replay = None
        last_operation_error = None
        for row in store.db.execute(
            "SELECT event, seq, body FROM events WHERE run = ? AND event IN "
            "('stage_started', 'stage_failed', 'checkpoint_saved', 'replay_passed', 'replay_failed', "
            "'operation_failed', 'run_running') ORDER BY seq", (run,),
        ):
            value = json.loads(row["body"])
            if row["event"] == "stage_started":
                active_stages.add(value["name"])
            elif row["event"] in ("stage_failed", "checkpoint_saved"):
                active_stages.discard(value["name"])
            elif row["event"].startswith("replay_"):
                last_replay = {"seq": row["seq"], "passed": row["event"] == "replay_passed", **value}
            elif row["event"] == "operation_failed":
                last_operation_error = value
            elif row["event"] == "run_running":
                last_operation_error = None
                active_stages.clear()
        tasks = []
        for task in status["tasks"]:
            if summary["status"] == "interrupted" and task["status"] == "running":
                task["status"] = "interrupted"
            fields = planned[task["id"]]
            tasks.append({**task, "instruction": fields["instruction"], "capability": fields["capability"],
                          "outputs": fields["outputs"], "max_attempts": fields.get("max_attempts", 3)})
        verified = status["verification"]
        hashes = verified["artifact_sha256"] if verified and summary["status"] == "succeeded" else {}
        return {
            **summary, "tasks": tasks, "verification": verified,
            "artifacts": [{"name": name, "sha256": hash_value} for name, hash_value in hashes.items()],
            "agents": [*(supervisor(label, record["config"], for_run=True) for label in SUPERVISORS),
                       *(worker_description(worker, record["config"].get("gateways")) for worker in record["config"]["workers"])],
            "plan": {"author": plan["author"], "reviewer": plan["reviewer"]} if plan else None,
            "stages": sorted(active_stages) if summary["status"] == "running" else [],
            "reviews": {label: store.checkpoint(run, f"result-review:{label}") for label in SUPERVISORS},
            "last_replay": last_replay, "operation_error": last_operation_error,
            "events": events, "cursor": events[-1]["seq"] if events else after,
            "metrics": store.run_metrics(run),
            "discovery_report": bool(hashes) and discovery.matches(record["spec"]),
            "literature_snapshot": discovery.matches(record["spec"]),
        }

    @staticmethod
    def artifact(store: Store, record: dict, name: str) -> dict:
        name = artifact_path(name)
        if campaign.campaign(record):
            selected = campaign.artifact(store, record, name)
            if selected is None:
                raise APIError(404, "Campaign artifact not found")
            return selected
        require(record["status"] == "succeeded", "Artifacts are available after successful publication")
        if name not in record["spec"]["outputs"]:
            raise APIError(404, "Artifact not found")
        root = store.root / record["id"] / "published"
        require(not root.is_symlink(), "Published directory is unsafe")
        data = capture_files(root / "artifacts", [name])
        expected = store.checkpoint(record["id"], "verification")["artifact_sha256"][name]
        if manifest(data)[name] != expected:
            raise APIError(409, "Artifact differs from its verified hash")
        return {"name": name, "content": data[name], "sha256": expected}

    @staticmethod
    def _ready(store: Store, config: dict) -> bool:
        if not config.get("gateways") or set(config.get("supervisors", {})) != set(SUPERVISORS):
            return False
        native = store.setting("supervisor_status") or {}
        for label in SUPERVISORS:
            settings = config["supervisors"][label]
            if settings.get("auth", "api_key" if "key_env" in settings else "session") == "session":
                if native.get(label, {}).get("authenticated") is not True:
                    return False
            elif not os.environ.get(settings["key_env"]):
                return False
        normalized = load_config(config, fixture=False, allow_paid=True)
        return bool(ModelPool(store, normalized).candidates())

    @staticmethod
    def _has_objective_workers(workers) -> bool:
        capabilities = {cap for row in workers for cap in row["capabilities"]}
        return {task["capability"] for task in objectives.TASKS} <= capabilities

    def _hosted_configuration(self, store: Store) -> dict:
        direct = self._managed_configuration(store)
        direct["workers"] = [worker for worker in direct["workers"] if store.available_model_slots(worker)]
        pinned = self._configured_ready_workers(store)
        if not pinned:
            return direct
        configured = self._live_config(store)
        return {**configured, "supervisors": {}, "workers": pinned + direct["workers"],
                "gateways": {**configured["gateways"], **direct["gateways"]}}

    def _configured_ready_workers(self, store):
        configured = self._live_config(store) if self.config else {}
        if not configured.get("gateways"):
            return []
        normalized = load_config({**configured, "supervisors": {}}, fixture=True, allow_paid=False)
        ready = ModelPool(store, normalized).candidates()
        return [worker for worker in configured["workers"] if worker["id"] in ready]

    def model_pool(self, store: Store) -> dict:
        config = self._live_config(store) if self.config else {}
        gateway = config.get("omniroute")
        provided = [supervisor(label, config, for_run=False) for label in SUPERVISORS]
        exact = None
        if config.get("gateways"):
            normalized = load_config(config, fixture=not config.get("supervisors"), allow_paid=True)
            exact = ModelPool(store, normalized).status()
            checks = store.setting("supervisor_status") or {}
            provided = [{**provider, "authenticated": checks.get(provider["id"], {}).get("authenticated")}
                        for provider in provided]
        return {
            "supervisors": provided,
            "workers": [worker_description(worker, config.get("gateways")) for worker in config.get("workers", [])],
            "mock_workers": [worker_description(worker) for worker in objectives.WORKERS],
            "gateway": {
                "configured": bool(gateway), "credential_ready": bool(gateway and os.environ.get(gateway["key_env"])),
                "routes": sorted(gateway["free_routes"]) if gateway else [],
            },
            "live_configured": bool(self.config),
            "live_ready": self._ready(store, config) and (self.allow_paid or (
                self.allow_subscription and all(row["auth"] == "session" for row in provided))),
            "hosted_ready": self._has_objective_workers(self._hosted_configuration(store)["workers"]),
            "paid_opt_in": self.allow_paid, "subscription_opt_in": self.allow_subscription, "exact_pool": exact,
            "legacy": bool(gateway), "inference_mode": MODE,
        }

    def save_workers(self, store: Store, body: dict) -> dict:
        object_fields(body, {"workers"}, set(), "pool update")
        current = self._live_config(store)
        if current.get("gateways"):
            authoritative = {worker["id"]: worker for worker in self.config["workers"]}
            require(isinstance(body["workers"], list), "workers must be a list")
            updated = {}
            for worker in body["workers"]:
                object_fields(worker, {"id", "priority", "enabled", "capabilities"}, set(), "worker settings")
                name = worker["id"]
                require(name in authoritative and name not in updated, "Unknown or duplicate pinned worker")
                updated[name] = {**authoritative[name], **worker}
            require(updated.keys() == authoritative.keys(), "Manage exact provider routes in the server configuration")
            config = {**current, "workers": list(updated.values())}
            load_config(config, fixture=not config.get("supervisors"), allow_paid=True)
            store.save_setting("workers", config["workers"])
            return self.model_pool(store)
        config = {**current, "workers": body["workers"]}
        load_config(config, fixture=False, allow_paid=True)
        routes = set(config["omniroute"]["free_routes"])
        require(all(worker["route"] in routes for worker in body["workers"]),
                "Every saved worker must use an authorized free route")
        store.save_setting("workers", body["workers"])
        return self.model_pool(store)

    def catalog(self, store: Store) -> dict:
        config = self._live_config(store)
        if config.get("gateways"):
            normalized = load_config(config, fixture=not config.get("supervisors"), allow_paid=True)
            store.save_setting("supervisor_status", {
                label: auth_status(label, settings) for label, settings in normalized["supervisors"].items()
            })
            ModelPool(store, normalized).discover()
            return self.model_pool(store)
        gateway = config["omniroute"]
        require(gateway is not None, "Configure OmniRoute before refreshing its catalog")
        # The operator sets the endpoint at startup. Browser input cannot choose a destination.
        token = os.environ.get(gateway["key_env"])
        require(bool(token), "Set the OmniRoute credential in the server environment")
        request = urllib.request.Request(
            (self.catalog_url or gateway["base_url"]) + "/models",
            headers={"Authorization": "Bearer " + token, "Accept": "application/json"},
        )
        try:
            with urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect()).open(request, timeout=8) as source:
                payload = source.read(2 * 1024 * 1024 + 1)
            require(len(payload) <= 2 * 1024 * 1024, "OmniRoute catalog exceeds the response limit")
            data = json.loads(payload)
            require(isinstance(data, dict) and isinstance(data.get("data"), list), "Invalid OmniRoute catalog")
        except (urllib.error.URLError, OSError, ValueError) as exc:
            raise APIError(502, "Could not read the OmniRoute catalog from this host") from exc
        advertised = {item["id"] for item in data["data"]
                      if isinstance(item, dict) and isinstance(item.get("id"), str)}
        return {"available": sorted(advertised & set(gateway["free_routes"]))}

    def benchmark(self, store: Store) -> dict:
        config = self._live_config(store)
        normalized = load_config(config, fixture=not config.get("supervisors"), allow_paid=True)
        require(bool(normalized["gateways"]), "Configure strict free gateways before benchmarking")
        ModelPool(store, normalized).measure()
        return self.model_pool(store)


def make_server(dashboard: Dashboard, port: int) -> ThreadingHTTPServer:
    class Handler(BaseHTTPRequestHandler):
        server_version = "research-swarm"
        sys_version = ""
        timeout = 15

        def log_message(self, fmt, *args):
            return

        def _send(self, status: int, content: bytes, media: str, *, filename: str | None = None) -> None:
            self.send_response(status)
            self.send_header("Content-Type", media)
            self.send_header("Content-Length", str(len(content)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header(
                "Content-Security-Policy",
                "default-src 'self'; frame-ancestors 'none'; object-src 'none'; base-uri 'none'; form-action 'self'",
            )
            if filename:
                self.send_header("Content-Disposition", f'attachment; filename="{filename}"')
            self.end_headers()
            self.wfile.write(content)

        def _json(self, status: int, body: dict) -> None:
            self._send(status, canonical(body).encode(), "application/json; charset=utf-8")

        def _body(self) -> dict:
            if self.headers.get_content_type() != "application/json":
                raise APIError(415, "Send an application/json body")
            length = int(self.headers.get("Content-Length", "0"))
            if not 1 <= length <= 65536:
                raise APIError(413, "Request body is empty or exceeds 64 KiB")
            return json.loads(self.rfile.read(length))

        def _dispatch(self) -> None:
            port = self.server.server_address[1]
            hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}
            host = self.headers.get("Host")
            if host not in hosts:
                raise APIError(403, "The dashboard accepts local hostnames only")
            if self.command != "GET" and self.headers.get("Origin") not in (None, f"http://{host}"):
                raise APIError(403, "Cross-origin changes are blocked")
            request = urlsplit(self.path)
            path = request.path
            if self.command == "GET" and path in STATIC:
                filename, media = STATIC[path]
                self._send(200, files("research_swarm").joinpath("web", filename).read_bytes(), media)
                return
            if self.command == "GET" and path.startswith("/api/verification"):
                from .verification.api import handle as verification_view
                try:
                    self._json(200, verification_view(dashboard.root, path))
                except (LookupError, SwarmError) as exc:
                    raise APIError(404, str(exc)) from exc
                return
            with closing(Store(dashboard.root)) as store:
                if self.command == "GET" and path == "/api/runs":
                    self._json(200, {"runs": [dashboard.summary(store, record) for record in store.run_summaries()]})
                elif self.command == "GET" and path == "/api/campaigns":
                    self._json(200, {"runs": [dashboard.summary(store, record) for record in store.run_summaries()
                                             if campaign.campaign(record)],
                                     "allow_subscription": dashboard.allow_subscription,
                                     "colab_configured": bool(dashboard.colab_python),
                                     "archive_configured": dashboard.research_repo is not None,
                                     "experiment_configured": bool(dashboard.experiment_image)})
                elif self.command == "POST" and path == "/api/campaigns":
                    self._json(202, dashboard.submit_campaign(store, self._body()))
                elif self.command == "POST" and path == "/api/runs":
                    self._json(202, dashboard.submit(store, self._body()))
                elif self.command == "GET" and path == "/api/pool":
                    self._json(200, dashboard.model_pool(store))
                elif self.command == "GET" and path == "/api/onboarding":
                    self._json(200, dashboard.onboarding(store))
                elif self.command == "GET" and path == "/api/onboarding/audit":
                    asset = files("research_swarm").joinpath("web", "provider-audit.json")
                    self._send(200, asset.read_bytes(), "application/json; charset=utf-8")
                elif self.command == "PUT" and path == "/api/onboarding/provider":
                    self._json(200, dashboard.save_provider_key(store, self._body()))
                elif self.command == "PUT" and path == "/api/onboarding/credential":
                    self._json(200, dashboard.save_credential(store, self._body()))
                elif self.command == "POST" and path == "/api/onboarding/check":
                    object_fields(self._body(), set(), set(), "connection check")
                    dashboard.inspect_keyless()
                    self._json(200, dashboard.onboarding(store))
                elif self.command == "POST" and path == "/api/onboarding/trial":
                    self._json(202, dashboard.start_public_trial(self._body()))
                elif self.command == "POST" and path in ("/api/onboarding/algorithm-trial", "/api/onboarding/algorithm-benchmark"):
                    self._json(202, dashboard.start_algorithm_experiment(self._body(), run=path.endswith("-trial")))
                elif self.command == "POST" and path == "/api/onboarding/discovery":
                    self._json(202, dashboard.start_discovery(self._body()))
                elif self.command == "PUT" and path == "/api/pool/workers":
                    self._json(200, dashboard.save_workers(store, self._body()))
                elif self.command == "POST" and path == "/api/pool/catalog":
                    object_fields(self._body(), set(), set(), "catalog request")
                    self._json(200, dashboard.catalog(store))
                elif self.command == "POST" and path == "/api/pool/benchmark":
                    object_fields(self._body(), set(), set(), "benchmark request")
                    self._json(200, dashboard.benchmark(store))
                else:
                    self._run_endpoint(dashboard, store, request)

        def _run_endpoint(self, service: Dashboard, store: Store, request) -> None:
            match = re.fullmatch(r"/api/runs/([0-9a-f]{16})(?:/(artifact|discovery|literature|resume|replay|pause))?", request.path)
            if not match:
                raise APIError(404, "Page or API endpoint not found")
            run, action = match.groups()
            try:
                record = store.run(run)
            except SwarmError as exc:
                raise APIError(404, "Run not found") from exc
            query = parse_qs(request.query)
            if self.command == "GET" and action is None:
                after = int(query.get("after", ["0"])[0])
                require(0 <= after <= 2**63 - 1, "Invalid event cursor")
                self._json(200, service.detail(store, record, after))
            elif self.command == "GET" and action == "artifact":
                artifact = service.artifact(store, record, query.get("name", [""])[0])
                if query.get("download") == ["1"]:
                    self._send(200, artifact["content"].encode(), "application/octet-stream",
                               filename=PurePosixPath(artifact["name"]).name)
                else:
                    self._json(200, artifact)
            elif self.command == "GET" and action == "discovery":
                if not discovery.matches(record["spec"]):
                    raise APIError(404, "Research discovery report not found")
                outputs = {name: service.artifact(store, record, name)["content"]
                           for name in record["spec"]["outputs"]}
                self._send(200, discovery.report(record["spec"], outputs).encode(), "text/plain; charset=utf-8",
                           filename="research-opportunities.md" if query.get("download") == ["1"] else None)
            elif self.command == "GET" and action == "literature":
                if not discovery.matches(record["spec"]):
                    raise APIError(404, "Literature snapshot not found")
                corpus = json.loads(record["spec"]["inputs"][discovery.CORPUS])
                self._json(200, corpus)
            elif self.command == "POST" and action in ("replay", "resume", "pause"):
                self._json(202, service.action(store, record, action, self._body()))
            else:
                raise APIError(405, "Method not allowed")

        def _handle(self) -> None:
            try:
                self._dispatch()
            except (BrokenPipeError, ConnectionResetError):
                pass
            except APIError as exc:
                self._json(exc.status, {"error": str(exc)})
            except (SwarmError, ValueError) as exc:
                self._json(400, {"error": str(exc)})
            except Exception:
                LOG.exception("Dashboard request failed")
                self._json(500, {"error": "The local server could not complete the request"})

        do_GET = do_POST = do_PUT = _handle

    return ThreadingHTTPServer(("127.0.0.1", port), Handler)
