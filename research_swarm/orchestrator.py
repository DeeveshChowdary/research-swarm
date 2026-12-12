"""Checkpointed execution of one operator task and its supervised plan."""

import json
import time
import uuid
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from .agents import Agents, secret
from .config import capabilities, load_config
from .model import SUPERVISORS, SwarmError, Unavailable, canonical, require, validate_plan, validate_review, validate_spec
from .runtime import Docker, capture_files, workspace, write_files
from .store import Store
from .verify import manifest, verify


def select_worker(task: dict, workers: list[dict], stats: dict, attempts: list[dict], active: Counter) -> dict | None:
    tried = {attempt["agent"] for attempt in attempts if attempt["status"] in ("failed", "unavailable")}
    candidates = []
    now = time.time()
    for worker in workers:
        name = worker["id"]
        successes, total, unavailable = stats.get(name, (0, 0, 0))
        if (
            task["capability"] in worker["capabilities"]
            and active[name] < worker.get("concurrency", 1)
            and now >= unavailable + worker.get("cooldown_seconds", 30)
        ):
            reliability = (successes + 1) / (total + 2)
            candidates.append(((name in tried, -worker.get("priority", 0), -reliability, name), worker))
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
    def __init__(self, store: Store, docker: Docker | None = None, *, demo_delay: float = 0):
        self.store = store
        self.docker = docker or Docker()
        self.demo_delay = demo_delay

    def start(self, spec: dict, raw_config: dict, *, fixture: bool = False, allow_paid: bool = False) -> str:
        spec = validate_spec(spec)
        config = load_config(raw_config, fixture=fixture, allow_paid=allow_paid)
        for agent in config["supervisors"].values():
            agent["image"] = self.docker.image_id(agent["image"])
        if config["omniroute"]:
            gateway = config["omniroute"]
            gateway["image"] = self.docker.image_id(gateway["image"])
        if config["verifier_image"]:
            config["verifier_image"] = self.docker.image_id(config["verifier_image"])

        run = uuid.uuid4().hex[:16]
        self.store.add_run(run, spec, config, fixture)
        return run

    def resume(self, run: str, *, allow_paid: bool = False) -> None:
        with self.store.lock(run) as root:
            record = self.store.run(run)
            if record["status"] == "succeeded":
                return
            config = record["config"]
            require(not config["supervisors"] or allow_paid, "Use --allow-paid to resume native supervisors")
            for agent in config["supervisors"].values():
                secret(agent["key_env"])
            if any("route" in worker for worker in config["workers"]):
                secret(config["omniroute"]["key_env"])
            self.store.recover(run)
            self.store.set_status(run, "running")
            try:
                self._execute(run, root, record["spec"], config)
            except Exception as exc:
                self.store.set_status(run, "failed", str(exc)[:1000])
                raise
            self.store.set_status(run, "succeeded")

    def _stage(self, run: str, name: str, call):
        saved = self.store.checkpoint(run, name)
        if saved is not None:
            return saved
        self.store.event(run, "stage_started", {"name": name})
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
        task_brief["checks"] = [{"id": check["id"], "kind": check["kind"]} for check in spec["checks"]]
        plans = {
            label: self._stage(run, f"plan:{label}", lambda: validate_plan(
                agents.plan(label, task_brief), spec, capabilities(config),
            ))
            for label in SUPERVISORS
        }

        def choose_plan() -> dict:
            primary = config["primary"]
            secondary = next(label for label in SUPERVISORS if label != primary)
            for author, reviewer in ((primary, secondary), (secondary, primary)):
                review = self._stage(run, f"plan-review:{reviewer}", lambda: validate_review(
                    agents.review(reviewer, "plan", task_brief, plans[author]),
                ))
                if review["approve"]:
                    return {"author": author, "reviewer": reviewer, **plans[author]}
            raise SwarmError("Both supervisors rejected their peer's plan")

        plan = self._stage(run, "plan", choose_plan)
        outputs = self._implement(run, root, agents, spec, plan, config)
        receipt = self._stage(run, "verification", lambda: self._verify(run, root, spec, outputs, config, "verify"))
        require(receipt["passed"], "Independent verification failed")
        reviews = {
            label: self._stage(run, f"result-review:{label}", lambda: validate_review(agents.review(
                label, "result", task_brief, {"files": outputs, "verification": receipt},
            )))
            for label in SUPERVISORS
        }
        require(all(review["approve"] for review in reviews.values()), "A supervisor rejected the result")
        self._publish(run, root, spec, outputs, receipt, reviews)

    def _implement(self, run: str, root: Path, agents: Agents, spec: dict, plan: dict, config: dict) -> dict:
        tasks = {task["id"]: task for task in plan["tasks"]}
        outputs = {
            task_id: value for task_id in tasks
            if (value := self.store.checkpoint(run, f"output:{task_id}")) is not None
        }
        with ThreadPoolExecutor(max_workers=config["parallelism"]) as pool:
            while len(outputs) < len(tasks):
                history = self.store.attempts(run)
                reliability = self.store.reliability()
                active = Counter()
                submitted = {}
                exhausted = []
                for task_id, task in tasks.items():
                    if len(submitted) == config["parallelism"]:
                        break
                    if task_id in outputs or not set(task["depends_on"]) <= outputs.keys():
                        continue
                    attempts = [attempt for attempt in history if attempt["task"] == task_id]
                    failures = [attempt for attempt in attempts if attempt["status"] in ("failed", "unavailable")]
                    if len(failures) >= task.get("max_attempts", 3):
                        exhausted.append(task_id)
                        continue
                    agent = self._assign(task, config, reliability, attempts, active)
                    if agent is None:
                        continue
                    number = len(attempts) + 1
                    inputs = spec["inputs"].copy()
                    for dependency in task["depends_on"]:
                        inputs.update(outputs[dependency])
                    local = workspace(root / "workspaces", f"{task_id}-{number}", inputs)
                    self.store.start_attempt(run, task_id, number, agent, local)
                    active[agent["id"]] += 1
                    feedback = failures[-1]["error"] if failures else None
                    future = pool.submit(_attempt, agents, agent, task, spec, inputs, local, feedback, self.demo_delay)
                    submitted[future] = (task_id, number)
                if not submitted:
                    if exhausted:
                        raise SwarmError(f"Retry budget exhausted for: {', '.join(exhausted)}")
                    raise SwarmError("No eligible workers are available. Resume after provider cooldown.")
                for future in as_completed(submitted):
                    task_id, number = submitted[future]
                    status, error, result, events = future.result()
                    self.store.finish_attempt(run, task_id, number, status, error, result, events)
                    if result is not None:
                        outputs[task_id] = result
        return {name: contents for result in outputs.values() for name, contents in result.items()}

    @staticmethod
    def _assign(task: dict, config: dict, reliability: dict, attempts: list[dict], active: Counter) -> dict | None:
        executor = task.get("executor", "worker")
        if executor != "worker":
            return {"id": executor} if not active[executor] else None
        return select_worker(task, config["workers"], reliability, attempts, active)

    def _verify(self, run: str, root: Path, spec: dict, outputs: dict, config: dict, label: str) -> dict:
        return verify(
            spec, outputs, root / "workspaces", self.docker, config["verifier_image"],
            log=lambda event, body: self.store.event(run, event, body), label=label,
        )

    def _publish(self, run: str, root: Path, spec: dict, outputs: dict, receipt: dict, reviews: dict) -> None:
        destination = root / "published"
        if not destination.exists():
            staged = workspace(root, "publication", {})
            artifacts = staged / "artifacts"
            artifacts.mkdir()
            write_files(artifacts, outputs)
            for name, value in {
                "task.json": canonical(spec) + "\n",
                "receipt.json": canonical({"verification": receipt, "supervisors": reviews}) + "\n",
            }.items():
                with (staged / name).open("x", encoding="utf-8") as output:
                    output.write(value)
            staged.rename(destination)
            self.store.event(run, "artifacts_published", {"path": "published/artifacts", "sha256": receipt["result_sha256"]})
        self._published(run, root, spec, receipt)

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
        require(recorded_spec == spec and receipt == {"verification": expected, "supervisors": reviews},
                "Published task or receipt differs from the recorded run")
        require(manifest(published) == expected["artifact_sha256"], "Published artifacts differ from the recorded hashes")
        return published

    def replay(self, run: str) -> dict:
        with self.store.lock(run) as root:
            record = self.store.run(run)
            require(record["status"] == "succeeded", "Only completed runs can be replayed")
            expected = self.store.checkpoint(run, "verification")
            spec = record["spec"]
            try:
                outputs = self._published(run, root, spec, expected)
                actual = self._verify(run, root, spec, outputs, record["config"], "replay")
                require(actual == expected, "Replay verification differs from the recorded result")
            except SwarmError as exc:
                self.store.event(run, "replay_failed", {"error": str(exc)})
                raise
            self.store.event(run, "replay_passed", {"sha256": actual["result_sha256"]})
            return actual

    def status(self, run: str) -> dict:
        record = self.store.run(run)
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
            "verification": receipt, "path": str(self.store.root / run / "published") if record["status"] == "succeeded" else None,
        }
