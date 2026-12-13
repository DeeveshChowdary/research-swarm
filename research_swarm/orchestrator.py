"""Checkpointed execution of one operator task and its supervised plan."""

import json
import time
import uuid
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from . import algorithm_trial, campaign, discovery, experiment, remote_trial
from .agents import Agents
from .config import capabilities, load_config, require_supervisor_authorization
from .gateways import identity
from .inference import require_remote_config
from .model import SUPERVISORS, SwarmError, Unavailable, canonical, digest, require, validate_plan, validate_review, validate_spec
from .pool import ModelPool
from .runtime import Docker, capture_files, worker_capacity, workspace, write_files
from .store import Store
from .supervisors import require_auth
from .verification import ModelOpinion, ReportStore, Sandbox
from .verification.challengers import acquire
from .verification.integration import assess, decide, revision_evidence
from .verify import manifest, verify


def select_worker(
    task: dict, workers: list[dict], stats: dict, attempts: list[dict], active: Counter,
    *, primary_gateway: str | None = None,
) -> dict | None:
    tried = {attempt["agent"] for attempt in attempts if attempt["status"] in ("failed", "unavailable")}
    candidates = []
    now = time.time()
    ordered = task.get("worker_candidates")
    for worker in workers:
        name = worker["id"]
        successes, total, unavailable = stats.get(name, (0, 0, 0))
        key = identity(worker) if "gateway" in worker else name
        if (
            task["capability"] in worker["capabilities"]
            and (not ordered or name in ordered)
            and active[key] < worker.get("concurrency", 1)
            and now >= unavailable + worker.get("cooldown_seconds", 30)
        ):
            reliability = (successes + 1) / (total + 2)
            candidates.append((
                (name in tried, ordered.index(name) if ordered else 0, worker.get("gateway") != primary_gateway,
                 -worker.get("priority", 0), -reliability, name), worker,
            ))
    return min(candidates, key=lambda item: item[0])[1] if candidates else None


def _attempt(
    agents: Agents, agent: dict, task: dict, spec: dict, inputs: dict, root: Path,
    feedback: str | None, demo_delay: float = 0,
):
    events = []

    def audit(name, details):
        events.append((name, details))

    try:
        if demo_delay:
            time.sleep(demo_delay)
        output = agents.implement(agent, task, spec, inputs, root, feedback, audit)
        return "passed", None, output, events
    except Unavailable as exc:
        return "unavailable", str(exc), None, events
    except (SwarmError, OSError) as exc:
        return "failed", str(exc)[:1000], None, events


class Orchestrator:
    def __init__(self, store: Store, docker: Docker | None = None, *, demo_delay: float = 0, colab_python=None):
        self.store = store
        self.docker = docker or Docker()
        self.demo_delay = demo_delay
        self.colab_python = colab_python

    def start(self, spec: dict, raw_config: dict, *, fixture: bool = False, allow_paid: bool = False,
              allow_subscription: bool = False, public_discovery: bool = False) -> str:
        spec = validate_spec(spec)
        workers = raw_config.get("workers", [])
        supervisor_trial = (fixture and allow_subscription and not allow_paid and isinstance(workers, list)
                            and 1 <= len(workers) <= 2 and all(isinstance(worker, dict) and "id" in worker for worker in workers)
                            and set(raw_config.get("supervisors", {})) == set(SUPERVISORS)
                            and spec == validate_spec(remote_trial.spec(workers, supervisor_trial=True)))
        config = load_config(raw_config, fixture=fixture, allow_paid=allow_paid, allow_subscription=allow_subscription,
                             supervisor_trial=supervisor_trial)
        config["verification_protocol"] = 1
        if supervisor_trial:
            require(len(config["workers"]) == len(workers)
                    and all(worker.get("gateway") in config["gateways"] and worker["capabilities"] == ["math"]
                            for worker in config["workers"])
                    and all(gateway["kind"] in ("aihorde", "managed")
                    for gateway in config["gateways"].values()), "The supervisor trial needs pinned hosted public math routes")
            config["supervisor_trial"] = True
        if config["supervisors"]:
            config["supervisor_usage"] = "included_subscription" if allow_subscription else "paid_authorized"
        if public_discovery:
            require(discovery.matches(spec) and fixture and not spec["checks"] and not config["supervisors"],
                    "Anonymous discovery is restricted to the bundled public literature workflow")
            config["public_discovery"] = True
        require(not config["omniroute"], "Legacy OmniRoute combos are not safe for exact attribution. Migrate to gateways.")
        if any(gateway["kind"] == "aihorde" for gateway in config["gateways"].values()):
            require((remote_trial.matches(spec) or algorithm_trial.matches(spec) or public_discovery)
                    and (not config["supervisors"] or supervisor_trial) and not spec["checks"],
                    "Anonymous AI Horde is reserved for the fixed public data trial")
        for agent in config["supervisors"].values():
            if "image" in agent:
                agent["image"] = self.docker.image_id(agent["image"])
        for gateway in config["gateways"].values():
            if "image" in gateway:
                gateway["image"] = self.docker.image_id(gateway["image"])
        if config["verifier_image"]:
            config["verifier_image"] = self.docker.image_id(config["verifier_image"])

        run = uuid.uuid4().hex[:16]
        self.store.add_run(run, spec, config, fixture)
        return run

    def resume(self, run: str, *, allow_paid: bool = False, allow_subscription: bool = False) -> None:
        with self.store.lock(run) as root:
            record = self.store.run(run)
            if record["status"] == "succeeded":
                return
            if campaign.campaign(record):
                campaign.resume(self.store, record, root, self.docker, allow_paid=allow_paid,
                                allow_subscription=allow_subscription, colab_python=self.colab_python)
                return
            config = record["config"]
            require_remote_config(config)
            if config.get("supervisor_usage") == "included_subscription":
                require(allow_subscription and not allow_paid, "Resume this run using the included subscription policy")
            require_supervisor_authorization(config["supervisors"], allow_paid=allow_paid,
                                             allow_subscription=allow_subscription)
            require(not config.get("omniroute"), "Legacy OmniRoute combos cannot be resumed with strict attribution")
            self.store.recover(run)
            self.store.set_status(run, "running")
            try:
                for label, agent in config["supervisors"].items():
                    require_auth(label, agent, root)
                if config.get("gateways") and self.store.checkpoint(run, "verification") is None:
                    require(ModelPool(self.store, config, self.docker).candidates(refresh=True),
                            "No verified free workers are ready. Check gateway status and run pool benchmarks.")
                self._execute(run, root, record["spec"], config)
            except Exception as exc:
                self.store.set_status(run, "failed", str(exc)[:1000])
                raise
            self.store.set_status(run, "succeeded")

    def _stage(self, run: str, name: str, call, *, actor: dict | None = None):
        saved = self.store.checkpoint(run, name)
        if saved is not None:
            return saved
        self.store.event(run, "stage_started", {"name": name, "identity": actor} if actor else {"name": name})
        try:
            if self.demo_delay and name != "plan":
                time.sleep(self.demo_delay / 3)
            value = call()
        except Exception as exc:
            self.store.event(run, "stage_failed", {"name": name, "error": str(exc)[:1000]})
            raise
        self.store.save(run, name, value)
        return value

    def _execute(self, run: str, root: Path, spec: dict, config: dict) -> None:
        agents = Agents(config, root / "workspaces", self.docker)
        task_brief = {key: spec[key] for key in ("objective", "inputs", "outputs")}
        task_brief["checks"] = [{"id": check["id"], "kind": check["kind"]}
                                for check in (*spec["checks"], *spec.get("scientific_checks", []))]

        def checked(plan: dict) -> dict:
            proposal = validate_plan(plan, spec, capabilities(config), {worker["id"] for worker in config["workers"]})
            if config.get("supervisor_trial"):
                return remote_trial.check_supervisor_plan(proposal, task_brief)
            return experiment.check_plan(task_brief, proposal)

        plans = {
            label: self._stage(run, f"plan:{label}", lambda: checked(agents.plan(label, task_brief)),
                               actor=self._supervisor_identity(config, label))
            for label in SUPERVISORS
        }

        def choose_plan() -> dict:
            primary = config["primary"]
            secondary = next(label for label in SUPERVISORS if label != primary)
            for author, reviewer in ((primary, secondary), (secondary, primary)):
                proposed = plans[author]
                review = self._stage(run, f"plan-review:{reviewer}", lambda: validate_review(
                    agents.review(reviewer, "plan", task_brief, proposed),
                ), actor=self._supervisor_identity(config, reviewer))
                if review["approve"]:
                    return {"author": author, "reviewer": reviewer, **proposed}
                self.store.event(run, "supervisor_disagreement", {
                    "stage": "plan", "author": author, "reviewer": reviewer, "reason": review["reason"],
                })
                if author in config["supervisors"] and not config.get("supervisor_trial"):
                    replacement = self._stage(run, f"plan-revision:{author}", lambda: checked(agents.plan(
                        author, task_brief, {"proposal": proposed, "peer_plan": plans[reviewer], "feedback": review},
                    )), actor=self._supervisor_identity(config, author))
                    followup = self._stage(run, f"plan-revision-review:{reviewer}", lambda: validate_review(
                        agents.review(reviewer, "plan", task_brief, replacement),
                    ), actor=self._supervisor_identity(config, reviewer))
                    if followup["approve"]:
                        self.store.event(run, "supervisor_agreement", {
                            "stage": "plan", "author": author, "reviewer": reviewer, "reason": followup["reason"],
                        })
                        return {"author": author, "reviewer": reviewer, **replacement}
            raise SwarmError("Both supervisors rejected their peer's plan")

        plan = self._stage(run, "plan", choose_plan)
        outputs = self._implement(run, root, agents, spec, plan, config)
        if config["supervisors"] or spec.get("scientific_checks"):
            self._supervised_result(run, root, agents, task_brief, spec, plan, config, outputs)
            return
        receipt = self._stage(run, "verification", lambda: self._verify(run, root, spec, outputs, config, "verify"))
        reports = self._scientific_reports(run, agents, spec, plan, config, outputs, receipt, "verify")
        reviews = {
            label: self._stage(run, f"result-review:{label}", lambda: validate_review(agents.review(
                label, "result", task_brief, {"files": outputs, "verification": receipt},
            )))
            for label in SUPERVISORS if receipt["passed"]
        }
        evidence = self._scientific_decision(run, spec, config, receipt, reports, reviews, "verify")
        if evidence:
            self._stage(run, "scientific-result", lambda: evidence)
        require(receipt["passed"], "Independent verification failed")
        require(all(review["approve"] for review in reviews.values()), "A supervisor rejected the result")
        require(not evidence or evidence["status"] == "verified", "Scientific verification was not accepted")
        self._publish(run, root, spec, outputs, receipt, reviews)

    @staticmethod
    def _supervisor_identity(config: dict, label: str) -> dict | None:
        settings = config["supervisors"].get(label)
        if settings:
            return {"provider": "anthropic" if label == "claude" else "openai",
                    "model": settings["model"], "auth": settings.get("auth", "api_key"),
                    "attribution": "requested-cli-model"}
        return None

    def _supervised_result(self, run, root, agents, brief, spec, plan, config, outputs) -> None:
        tasks = {task["id"] for task in plan["tasks"]}
        notes = None
        earlier_verified = None
        for iteration in range(2):
            suffix = f":{iteration}"
            phase = "verify" + str(iteration)
            receipt = self._stage(run, "verify-round" + suffix, lambda: self._verify(
                run, root, spec, outputs, config, phase,
            ))
            reports = self._scientific_reports(run, agents, spec, plan, config, outputs, receipt, phase)
            feedback = revision_evidence(reports)
            prelim = self._scientific_decision(run, spec, config, receipt, reports, {}, phase, publish=False)
            passed = receipt["passed"] and (not prelim or prelim["status"] == "verified")
            reviews = {
                label: self._stage(run, f"review-round:{label}" + suffix, lambda: validate_review(agents.review(
                    label, "result", brief, {
                        "files": outputs, "verification": {**receipt, "passed": passed, "evidence": prelim},
                        "counterexamples_and_findings": feedback, "plan": plan, "previous_revisions": notes,
                    },
                ), tasks), actor=self._supervisor_identity(config, label))
                for label in SUPERVISORS
            }
            evidence = self._scientific_decision(run, spec, config, receipt, reports, reviews, phase)
            if passed and (not evidence or evidence["status"] == "verified") and all(review["approve"] for review in reviews.values()):
                self._stage(run, "verification", lambda: receipt)
                if evidence:
                    self._stage(run, "scientific-result", lambda: evidence)
                for label, review in reviews.items():
                    self._stage(run, f"result-review:{label}", lambda: review)
                if iteration:
                    self.store.event(run, "supervisor_agreement", {
                        "stage": "result", "round": iteration, "sha256": receipt["result_sha256"],
                    })
                self._publish(run, root, spec, outputs, receipt, reviews)
                return
            if iteration == 0:
                if passed and config.get("supervisor_trial"):
                    earlier_verified = outputs
                self.store.event(run, "supervisor_disagreement", {
                    "stage": "result", "verification_passed": passed, "reviews": reviews,
                })
                notes = self._stage(run, "revision", lambda: self._revision(run, plan, spec, receipt, reviews, feedback))
                if notes["tasks"]:
                    outputs = self._implement(run, root, agents, spec, plan, config, revision=notes)
                    continue
            if earlier_verified is not None and not passed and self._review_earlier_trial_candidate(
                run, root, agents, brief, spec, plan, config, earlier_verified, notes,
            ):
                return
            self._stage(run, "verification", lambda: receipt)
            if evidence:
                self._stage(run, "scientific-result", lambda: evidence)
            for label, review in reviews.items():
                self._stage(run, f"result-review:{label}", lambda: review)
            raise SwarmError("Independent verification or supervisor approval failed after review")

    def _review_earlier_trial_candidate(self, run, root, agents, brief, spec, plan, config, outputs, notes):
        """Re-verify a saved candidate when the bounded revision regresses."""
        phase = "verify-fallback"
        receipt = self._stage(run, phase, lambda: self._verify(run, root, spec, outputs, config, phase))
        reports = self._scientific_reports(run, agents, spec, plan, config, outputs, receipt, phase)
        preliminary = self._scientific_decision(run, spec, config, receipt, reports, {}, phase, publish=False)
        if not receipt["passed"] or preliminary["status"] != "verified":
            return False
        tasks = {task["id"] for task in plan["tasks"]}
        reviews = {
            label: self._stage(run, f"fallback-review:{label}", lambda: validate_review(agents.review(
                label, "result", brief, {"files": outputs, "plan": plan, "previous_revisions": notes,
                                         "verification": {**receipt, "evidence": preliminary},
                                         "assessment": "Earlier unchanged worker output after the later revision failed"},
            ), tasks), actor=self._supervisor_identity(config, label))
            for label in SUPERVISORS
        }
        evidence = self._scientific_decision(run, spec, config, receipt, reports, reviews, phase)
        if evidence["status"] != "verified" or not all(review["approve"] for review in reviews.values()):
            return False
        # A resumed rejected trial can already have terminal aliases. Retain
        # their original bodies as well as the per-round evidence and events.
        if self.store.checkpoint(run, "trial-fallback-selected") is None:
            with self.store.db:
                self.store.db.executemany("UPDATE checkpoints SET name = ? WHERE run = ? AND name = ?", [
                    ("before-fallback:" + name, run, name)
                    for name in ("verification", "scientific-result", *(f"result-review:{label}" for label in SUPERVISORS))
                ])
                self.store._save(run, "trial-fallback-selected", {"sha256": receipt["result_sha256"],
                                                                 "source_round": "verify0"})
        self._stage(run, "verification", lambda: receipt)
        self._stage(run, "scientific-result", lambda: evidence)
        for label, review in reviews.items():
            self._stage(run, f"result-review:{label}", lambda: review)
        self._publish(run, root, spec, outputs, receipt, reviews)
        return True

    def _revision(self, run: str, plan: dict, spec: dict, receipt: dict, reviews: dict, feedback: dict) -> dict:
        requested = {}
        for label, review in reviews.items():
            for task, instruction in review.get("revisions", {}).items():
                requested.setdefault(task, {})[label] = instruction
        output_tasks = {output: task["id"] for task in plan["tasks"] for output in task["outputs"]}
        for check in spec.get("scientific_checks", []):
            if check["id"] in feedback:
                requested.setdefault(output_tasks[check["output"]], {})
        if not requested and not receipt["passed"]:
            requested = {task["id"]: {} for task in plan["tasks"]}
        affected = set(requested)
        while (added := {task["id"] for task in plan["tasks"] if affected.intersection(task["depends_on"])}) - affected:
            affected.update(added)
        return {
            "tasks": sorted(affected), "instructions": requested,
            "reviews": reviews,
            "evidence": {"operator": [{"id": check["id"], "errors": check["errors"]}
                                      for check in receipt["checks"] if not check["passed"]],
                         "scientific": feedback},
            "attempt_cutoffs": {task["id"]: sum(row["task"] == task["id"] for row in self.store.attempts(run))
                                for task in plan["tasks"]},
        }

    def _implement(
        self, run: str, root: Path, agents: Agents, spec: dict, plan: dict, config: dict,
        *, revision: dict | None = None,
    ) -> dict:
        tasks = {task["id"]: task for task in plan["tasks"]}
        affected = set(revision["tasks"]) if revision else set()
        pool_state = ModelPool(self.store, config, self.docker)

        def output_key(task_id: str) -> str:
            return f"{task_id}:revision" if task_id in affected else task_id

        outputs = {
            task_id: value for task_id in tasks
            if (value := self.store.checkpoint(run, f"output:{output_key(task_id)}")) is not None
        }
        capacity = worker_capacity(config["parallelism"])
        with ThreadPoolExecutor(max_workers=capacity) as pool:
            while len(outputs) < len(tasks):
                history = self.store.attempts(run)
                reliability = self.store.reliability()
                ready = pool_state.candidates() if config.get("gateways") else {}
                active = Counter()
                submitted = {}
                exhausted = []
                for task_id, task in tasks.items():
                    if len(submitted) == capacity:
                        break
                    if task_id in outputs or not set(task["depends_on"]) <= outputs.keys():
                        continue
                    attempts = [attempt for attempt in history if attempt["task"] == task_id]
                    prior_failures = [attempt for attempt in attempts if attempt["status"] in ("failed", "unavailable")]
                    cutoff = revision["attempt_cutoffs"][task_id] if revision else 0
                    failures = [attempt for attempt in prior_failures if attempt["number"] > cutoff]
                    budget = task.get("max_attempts", 3) + int(bool(revision) and algorithm_trial.matches(spec))
                    previous = attempts[-1] if attempts else None
                    if config.get("supervisor_trial"):
                        if revision:
                            producer = next((row for row in reversed(attempts)
                                             if row["number"] <= cutoff and row["status"] == "passed"), None)
                            if producer:
                                ordered = sorted(task["worker_candidates"], key=lambda name: name == producer["agent"])
                                task = {**task, "worker_candidates": ordered}
                                if previous == producer:
                                    previous = {**previous, "error": "Independent verification or review requested a revision"}
                        budget = max(budget, len(task["worker_candidates"]))
                        if budget == 1 and failures and all(
                            attempt["error"] == remote_trial.INVALID_ANSWER for attempt in failures
                        ):
                            budget += 2
                    if len(failures) >= budget:
                        exhausted.append(task_id)
                        continue
                    reservation = None
                    candidates = [
                        worker for worker in config["workers"] if "gateway" not in worker or worker["id"] in ready
                    ]
                    agent = self._assign(task, config, reliability, failures, active, candidates)
                    while agent and "gateway" in agent:
                        public = config["gateways"][agent["gateway"]]["kind"] in ("aihorde", "managed")
                        reservation = self.store.reserve_model(agent, 1 if public else 8, minimum=1 if public else 2,
                                                               machine_capacity=capacity)
                        if reservation:
                            pool_limit = ready[agent["id"]]["context_limit"]
                            agent = {**agent, "request_budget": reservation[1]}
                            if pool_limit:
                                agent["context_limit"] = pool_limit
                            break
                        candidates = [candidate for candidate in candidates if "gateway" not in candidate
                                      or identity(candidate) != identity(agent)]
                        agent = self._assign(task, config, reliability, failures, active, candidates)
                    if agent is None:
                        continue
                    number = len(attempts) + 1
                    inputs = spec["inputs"].copy()
                    for dependency in task["depends_on"]:
                        inputs.update(outputs[dependency])
                    local = workspace(root / "workspaces", f"{task_id}-{number}", inputs)
                    self.store.start_attempt(run, task_id, number, agent, local, previous)
                    active[identity(agent) if "gateway" in agent else agent["id"]] += 1
                    feedback = failures[-1]["error"] if failures else None
                    work = task
                    if revision:
                        work = {**task, "revision": {
                            "feedback": revision["instructions"].get(task_id, {}), "evidence": revision["evidence"],
                        }}
                    future = pool.submit(_attempt, agents, agent, work, spec, inputs, local, feedback, self.demo_delay)
                    submitted[future] = (task_id, number, reservation)
                if not submitted:
                    if exhausted:
                        raise SwarmError(f"Retry budget exhausted for: {', '.join(exhausted)}")
                    raise SwarmError("No eligible workers are available. Refresh the pool or resume after provider cooldown.")
                for future in as_completed(submitted):
                    task_id, number, reservation = submitted[future]
                    status, error, result, events = future.result()
                    if reservation:
                        calls = [event for name, event in events if name == "gateway_call"]
                        retry = max((call["quota"].get("retry_after", 0) for call in calls), default=0)
                        self.store.finish_model(reservation[0], len(calls) if calls else None, retry)
                    self.store.finish_attempt(run, task_id, number, status, error, result, events,
                                              output_key=output_key(task_id))
                    if result is not None:
                        outputs[task_id] = result
        return {name: contents for result in outputs.values() for name, contents in result.items()}

    def _assign(
        self, task: dict, config: dict, reliability: dict, attempts: list[dict], active: Counter, candidates: list[dict],
    ) -> dict | None:
        executor = task.get("executor", "worker")
        if executor != "worker":
            return {"id": executor, "supervisor_identity": self._supervisor_identity(config, executor)} if not active[executor] else None
        return select_worker(task, candidates, reliability, attempts, active, primary_gateway=config.get("primary_gateway"))

    def _verify(self, run: str, root: Path, spec: dict, outputs: dict, config: dict, label: str) -> dict:
        return verify(
            spec, outputs, root / "workspaces", self.docker, config["verifier_image"],
            log=lambda event, body: self.store.event(run, event, body), label=label,
        )

    def _scientific_reports(self, run, agents, spec, plan, config, outputs, receipt, phase):
        if not config.get("verification_protocol"):
            return []
        sandbox = self._scientific_sandbox(config)
        challenges = self._stage(run, f"challenge-inputs:{phase}", lambda: acquire(
            self.store, run, agents, config, spec, outputs, plan,
            prior=self.store.checkpoint(run, "challenge-inputs:verify0") if phase == "verify1" else None,
            previous_reports=(self.store.checkpoint(run, "scientific-reports:verify0") or []) if phase == "verify1" else [],
        ))
        return self._stage(run, f"scientific-reports:{phase}", lambda: assess(
            spec, outputs, receipt, sandbox, challenges, round_number=int(phase == "verify1"),
        ))

    def _scientific_sandbox(self, config):
        image = config.get("verifier_image")
        return Sandbox(docker=self.docker, image=image) if image else Sandbox()

    def _scientific_decision(self, run, spec, config, receipt, reports, reviews, phase, *, publish=True):
        if not config.get("verification_protocol"):
            return None
        report_id = f"{run}-{phase}"
        opinions = [
            ModelOpinion(self._supervisor_identity(config, label)["model"] if label in config["supervisors"]
                         else f"mock-{label}", "approve" if review["approve"] else "reject", review["reason"])
            for label, review in sorted(reviews.items())
        ]
        history = [self.store.checkpoint(run, "revision")] if phase == "verify1" else []
        record = decide(report_id, spec, reports, bool(config["verifier_image"]), opinions, history=history)
        challenges = self.store.checkpoint(run, f"challenge-inputs:{phase}")
        scope = "declared-contracts" if spec.get("scientific_checks") else "operator-checks"
        summary = {
            "id": report_id, "phase": phase, "status": record["decision"]["status"], "scope": scope,
            "sha256": digest({"decision": record["decision"]["sha256"], "operator_receipt": receipt["result_sha256"],
                              "challenges": challenges}),
            "assurance": record["decision"]["assurance"], "tests_passed": record["summary"]["tests_passed"],
            "tests_failed": record["summary"]["tests_failed"], "counterexamples": record["summary"]["counterexamples"],
        }
        if publish:
            record.update(group="swarm", kind=scope, run_id=run, challenges=challenges,
                          task={"title": spec["objective"]}, execution=self.store.execution_source(run, config))
            record["reports"] = reports
            ReportStore(self.store.root / "verification").save_evaluation(record)
            self.store.event(run, "scientific_decision", summary)
        return summary

    def _publish(self, run: str, root: Path, spec: dict, outputs: dict, receipt: dict, reviews: dict) -> None:
        destination = root / "published"
        if not destination.exists():
            staged = workspace(root, "publication", {})
            artifacts = staged / "artifacts"
            artifacts.mkdir()
            write_files(artifacts, outputs)
            for name, value in {
                "task.json": canonical(spec) + "\n",
                "receipt.json": canonical(self._publication_receipt(run, receipt, reviews)) + "\n",
            }.items():
                with (staged / name).open("x", encoding="utf-8") as output:
                    output.write(value)
            staged.rename(destination)
            self.store.event(run, "artifacts_published", {"path": "published/artifacts", "sha256": receipt["result_sha256"]})
        self._published(run, root, spec, receipt)

    def _publication_receipt(self, run, receipt, reviews):
        result = {"verification": receipt, "supervisors": reviews}
        evidence = self.store.checkpoint(run, "scientific-result")
        if evidence:
            result["scientific_verification"] = evidence
        return result

    def _published(self, run: str, root: Path, spec: dict, expected: dict) -> dict:
        destination = root / "published"
        require(destination.is_dir() and not destination.is_symlink(), "Published directory is missing or unsafe")
        try:
            recorded_spec = json.loads((destination / "task.json").read_text(encoding="utf-8"))
            receipt = json.loads((destination / "receipt.json").read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise SwarmError(f"Published task or receipt is unreadable for {run}") from exc
        artifact_root = destination / "artifacts"
        published = capture_files(artifact_root, spec["outputs"])
        names = {
            path.relative_to(artifact_root).as_posix() for path in artifact_root.rglob("*")
            if not path.is_dir() or path.is_symlink()
        }
        require(names == set(published), "Published artifacts contain undeclared files")
        reviews = {label: self.store.checkpoint(run, f"result-review:{label}") for label in SUPERVISORS}
        require(recorded_spec == spec and receipt == self._publication_receipt(run, expected, reviews),
                "Published task or receipt differs from the recorded run")
        require(manifest(published) == expected["artifact_sha256"], "Published artifacts differ from the recorded hashes")
        return published

    def replay(self, run: str) -> dict:
        with self.store.lock(run) as root:
            record = self.store.run(run)
            if campaign.campaign(record):
                return campaign.replay(self.store, record)
            require(record["status"] == "succeeded", "Only completed runs can be replayed")
            expected = self.store.checkpoint(run, "verification")
            spec = record["spec"]
            try:
                outputs = self._published(run, root, spec, expected)
                actual = self._verify(run, root, spec, outputs, record["config"], "replay")
                require(actual == expected, "Replay verification differs from the recorded result")
                evidence = self.store.checkpoint(run, "scientific-result")
                if evidence:
                    phase = evidence["phase"]
                    challenges = self.store.checkpoint(run, f"challenge-inputs:{phase}")
                    require(challenges is not None, "Recorded independent challenge inputs are missing")
                    reports = assess(spec, outputs, actual, self._scientific_sandbox(record["config"]), challenges,
                                     round_number=int(phase == "verify1"))
                    reviews = {label: self.store.checkpoint(run, f"result-review:{label}") for label in SUPERVISORS}
                    replayed = self._scientific_decision(run, spec, record["config"], actual, reports, reviews, phase,
                                                         publish=False)
                    require(replayed == evidence, "Scientific replay differs from the recorded evidence")
            except SwarmError as exc:
                self.store.event(run, "replay_failed", {"error": str(exc)})
                raise
            self.store.event(run, "replay_passed", {"sha256": actual["result_sha256"]})
            return actual

    def status(self, run: str) -> dict:
        record = self.store.run(run)
        if campaign.campaign(record):
            interrupted = record["status"] == "running" and not self.store.is_active(run)
            return {"run": run, "status": "interrupted" if interrupted else record["status"],
                    "error": record["error"], **campaign.state(self.store, record, interrupted=interrupted)}
        plan = self.store.checkpoint(run, "plan")
        attempts = self.store.attempts(run)
        tasks = []
        for task in (plan or {}).get("tasks", []):
            task_id = task["id"]
            task_attempts = [attempt for attempt in attempts if attempt["task"] == task_id]
            task_status = task_attempts[-1]["status"] if task_attempts else "pending"
            if task_status in ("failed", "unavailable") and len([
                attempt for attempt in task_attempts if attempt["status"] in ("failed", "unavailable")
            ]) < task.get("max_attempts", 3):
                task_status = "pending"
            if task_status == "pending" and any(not self.store.checkpoint(run, f"output:{dep}") for dep in task["depends_on"]):
                task_status = "blocked"
            tasks.append({"id": task_id, "status": task_status, "depends_on": task["depends_on"], "attempts": task_attempts})
        receipt = self.store.checkpoint(run, "verification")
        return {
            "run": run, "status": record["status"], "error": record["error"], "tasks": tasks,
            "verification": receipt, "scientific_verification": self.store.checkpoint(run, "scientific-result"),
            "path": str(self.store.root / run / "published") if record["status"] == "succeeded" else None,
        }
