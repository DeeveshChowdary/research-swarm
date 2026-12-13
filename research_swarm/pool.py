"""Discover and measure the explicitly authorized model pool."""

import json
import time
from pathlib import Path
from tempfile import TemporaryDirectory

from .gateways import adapter, assignment, credential_version, identity
from .inference import require_remote_target
from .model import SwarmError, Unavailable, digest, require
from .runtime import Docker, write_files

PROBE_TTL = 86400
CATALOG_TTL = 300
TOOL = {"type": "function", "function": {
    "name": "record_answer", "parameters": {
        "type": "object", "properties": {"value": {"type": "integer"}}, "required": ["value"],
    },
}}
CODING_TEST = """\
from solution import clamp
for a in range(-5, 6):
    for b in range(a, 8):
        for x in range(-8, 10):
            assert clamp(x, a, b) == min(max(x, a), b)
try:
    clamp(0, 5, 2)
except ValueError:
    pass
else:
    raise AssertionError("Inverted bounds must raise ValueError")
"""


def scope(worker: dict, gateway: dict) -> str:
    policy = {**assignment(worker), "kind": gateway["kind"], "endpoint": gateway["base_url"],
              "credential_source": gateway.get("key_env"), "catalog_id": worker.get("catalog_id"),
              "provider_alias": worker.get("provider_alias"), "simulation": gateway.get("simulation", False)}
    if version := credential_version(gateway):
        policy["credential_version"] = version
    return digest(policy)


def _reported_context(row: dict) -> int | None:
    for field in ("context_length", "context_window", "max_context_tokens", "contextLength"):
        value = row.get(field)
        if type(value) is int and value > 0:
            return value
    return None


class ModelPool:
    def __init__(self, store, config: dict, docker: Docker | None = None):
        self.store = store
        self.config = config
        self.docker = docker or Docker()

    def discover(self) -> dict:
        catalog = {}
        for name, settings in self.config.get("gateways", {}).items():
            client = adapter(settings, catalog=True)
            try:
                rows = client.catalog()
            except SwarmError as exc:
                catalog[name] = {
                    "scope": digest(settings.get("catalog_url", settings["base_url"])),
                    "checked": time.time(), "connected": False, "error": str(exc), "models": {},
                }
                continue
            models = {}
            inventory = {}
            for model, route in rows.items():
                if len(inventory) >= 1000 or model.lower() in ("auto", "default", "fusion", "router", "any"):
                    continue
                owner = route.get("owned_by")
                provider = owner if isinstance(owner, str) and len(owner) < 100 else "unknown"
                try:
                    require_remote_target(provider, model, model)
                except SwarmError:
                    continue
                inventory[model[:192]] = {"owner": provider, "available": route.get("available") is not False,
                                          "price_conflict": client.catalog_price_conflict(route),
                                          "free_advertised": route.get("is_free") is True,
                                          "context_limit": _reported_context(route)}
            for worker in self.config["workers"]:
                if worker.get("gateway") != name:
                    continue
                row = rows.get(worker.get("catalog_id", worker["route"]))
                if row is not None:
                    models[worker["route"]] = {
                        "advertised": client.advertised(worker, row), "pricing_conflict": client.catalog_price_conflict(row),
                        "context_limit": _reported_context(row), "owner": row.get("owned_by"),
                        "tool_advertised": "tools" in (row.get("supported_parameters") or []),
                    }
            catalog[name] = {
                "scope": digest(settings.get("catalog_url", settings["base_url"])),
                "checked": time.time(), "connected": True, "error": None, "models": models, "inventory": inventory,
            }
        self.store.save_setting("gateway_catalog", {**(self.store.setting("gateway_catalog") or {}), **catalog})
        return self.status()

    def status(self) -> dict:
        now = time.time()
        observed = self.store.setting("gateway_catalog") or {}
        measurements = self.store.benchmarks()
        reliability = self.store.reliability()
        telemetry = self.store.model_telemetry()
        gateways = {}
        targets = {}
        for name, settings in self.config.get("gateways", {}).items():
            snapshot = observed.get(name, {})
            if snapshot.get("scope") != digest(settings.get("catalog_url", settings["base_url"])):
                snapshot = {}
            if now - snapshot.get("checked", 0) > CATALOG_TTL:
                snapshot = {}
            gateways[name] = {"kind": settings["kind"], "connected": snapshot.get("connected"),
                              "simulation": settings.get("simulation", False),
                              "checked": snapshot.get("checked"), "error": snapshot.get("error"),
                              "inventory": snapshot.get("inventory", {})}
            targets[name] = snapshot.get("models", {})
        groups = {}
        for worker in self.config["workers"]:
            name = worker.get("gateway")
            if not name:
                continue
            model = targets[name].get(worker["route"], {})
            probe = measurements.get(scope(worker, self.config["gateways"][name]))
            quota = self.store.model_quota(worker)
            minimum = 1 if self.config["gateways"][name]["kind"] in ("aihorde", "managed") else 2
            full = (
                quota["retry_until"] > now or
                bool(quota["rpm"] and quota["minute_used"] + minimum > quota["rpm"]) or
                bool(quota["rpd"] and quota["day_used"] + minimum > quota["rpd"])
            )
            status = "unreachable" if gateways[name]["connected"] is False else "unverified"
            if model.get("pricing_conflict"):
                status = "pricing-conflict"
            elif gateways[name]["connected"] and not model.get("advertised"):
                status = "not-advertised"
            elif model.get("advertised"):
                status = "advertised"
                if probe and now - probe["tested"] < PROBE_TTL:
                    if self.config["gateways"][name]["kind"] == "managed":
                        from .managed import measured_capabilities

                        passed = set(worker["capabilities"]) <= set(measured_capabilities(probe))
                    else:
                        passed = all(probe["checks"].values())
                    status = "ready" if passed else "benchmark-failed"
                if worker["capabilities"] == ["coding"] and self.config["gateways"][name]["kind"] in ("managed", "aihorde"):
                    from . import algorithm_trial

                    probe = algorithm_trial.measured(self.store, worker, self.config["gateways"][name], records=measurements)
                    status = "ready" if algorithm_trial.ready(probe) else "benchmark-failed"
                elif worker["capabilities"] == ["research"] and self.config["gateways"][name]["kind"] in ("managed", "aihorde"):
                    from . import algorithm_trial

                    structured = algorithm_trial.measured(self.store, worker, self.config["gateways"][name], records=measurements)
                    if algorithm_trial.ready(structured):
                        probe = structured
                        status = "ready"
                if full:
                    status = "cooldown"
            successes, attempts, last_unavailable = reliability.get(worker["id"], (0, 0, 0))
            limits = [limit for limit in (worker.get("context_limit"), model.get("context_limit")) if limit]
            call = telemetry.get((name, *identity(worker)), {})
            last_probe = (probe["calls"] or [{}])[-1] if probe else {}
            row = {
                **assignment(worker), "id": worker["id"], "cost": worker["cost"],
                "capabilities": worker["capabilities"], "context_limit": min(limits) if limits else None,
                "status": status, "quota": quota, "benchmark": probe,
                "attempts": attempts, "successes": successes, "last_unavailable": last_unavailable,
                "provider_quota": call.get("quota", last_probe.get("quota", {})),
                "provider_limits": {key: worker.get("provider_" + key) for key in ("concurrency", "rpm", "rpd")},
                "last_provider_failure": call.get("failure"),
            }
            groups.setdefault(identity(worker), []).append(row)
        return {
            "gateways": gateways,
            "models": [{"provider": pair[0], "model": pair[1], "routes": rows} for pair, rows in sorted(groups.items())],
            "policy": {"free_workers_only": True, "primary": self.config.get("primary_gateway"),
                       "cross_gateway_failover": self.config.get("cross_gateway_failover", False)},
        }

    def candidates(self, *, refresh: bool = False) -> dict[str, dict]:
        state = self.discover() if refresh else self.status()
        eligible = {
            item["id"]: item for group in state["models"] for item in group["routes"]
            if item["status"] == "ready" and (
                item["gateway"] == state["policy"]["primary"] or state["policy"]["cross_gateway_failover"]
            )
        }
        return eligible

    def measure(self, names: set[str] | None = None) -> dict:
        state = self.discover()
        advertised = {
            row["id"] for group in state["models"] for row in group["routes"]
            if row["status"] in ("advertised", "ready", "benchmark-failed")
        }
        targets = [worker for worker in self.config["workers"] if worker["id"] in advertised
                   and (names is None or worker["id"] in names)]
        if not targets:
            return state
        image = self.docker.image_id(self.config["verifier_image"])
        for worker in targets:
            self._probe(worker, image)
        return self.status()

    def _probe(self, worker: dict, image: str) -> None:
        reservation = self.store.reserve_model(worker, 3, minimum=3)
        if reservation is None:
            return
        usage_id, _ = reservation
        name = worker["gateway"]
        settings = self.config["gateways"][name]
        client = adapter(settings, catalog=True)
        calls = []
        checks = dict.fromkeys(("tools", "structured", "coding"), False)
        failures = {}

        def reply(prompt: str, **extras):
            response = client.chat(worker, {
                "messages": [{"role": "user", "content": prompt}], "max_tokens": 384, **extras,
            }, calls.append)
            return response["choices"][0]["message"]

        steps = {
            "tools": lambda: reply(
                "Call record_answer with value 42. Do not answer in prose.", tools=[TOOL], tool_choice="required",
            ),
            "structured": lambda: reply('Return the JSON object {"value":42}.', response_format={"type": "json_object"}),
            "coding": lambda: reply(
                "Return a JSON object with a source string containing only Python code. Implement "
                "clamp(value, low, high) with inclusive limits. Raise ValueError when low > high.",
                response_format={"type": "json_object"},
            ),
        }
        try:
            for check, request in steps.items():
                try:
                    response = request()
                    if check == "tools":
                        function = response["tool_calls"][0]["function"]
                        require(function["name"] == "record_answer" and json.loads(function["arguments"]) == {"value": 42},
                                "Tool call did not match its contract")
                    elif check == "structured":
                        require(json.loads(response["content"]) == {"value": 42}, "JSON output did not match")
                    else:
                        solution = json.loads(response["content"])["source"]
                        with TemporaryDirectory(dir=self.store.root) as temp:
                            root = Path(temp)
                            write_files(root, {"solution.py": solution, "check.py": CODING_TEST})
                            result = self.docker.run(image, ["python", "check.py"], root, 20)
                        require(result.code == 0, "The generated code failed executable checks")
                    checks[check] = True
                except Unavailable as exc:
                    failures[check] = str(exc)
                    break
                except (SwarmError, KeyError, ValueError, IndexError, TypeError) as exc:
                    failures[check] = str(exc) if isinstance(exc, SwarmError) else "Invalid benchmark response"
                    if calls and calls[-1]["status"] == "failed":
                        break
        finally:
            retry = max((call["quota"].get("retry_after", 0) for call in calls), default=0)
            self.store.finish_model(usage_id, len(calls), retry)
        self.store.save_benchmark(scope(worker, settings), {
            "tested": time.time(), "checks": checks, "errors": failures, "calls": calls,
        })
