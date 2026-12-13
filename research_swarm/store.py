"""SQLite experiment history, with a process lock for each active run."""

import fcntl
import json
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path

from .gateways import assignment
from .model import SwarmError, canonical, require

SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (
    id TEXT PRIMARY KEY,
    created REAL NOT NULL,
    fixture INTEGER NOT NULL,
    spec TEXT NOT NULL,
    config TEXT NOT NULL,
    status TEXT NOT NULL,
    error TEXT
);
CREATE TABLE IF NOT EXISTS checkpoints (
    run TEXT NOT NULL REFERENCES runs(id),
    name TEXT NOT NULL,
    body TEXT NOT NULL,
    PRIMARY KEY (run, name)
);
CREATE TABLE IF NOT EXISTS attempts (
    run TEXT NOT NULL REFERENCES runs(id),
    task TEXT NOT NULL,
    number INTEGER NOT NULL,
    agent TEXT NOT NULL,
    workspace TEXT NOT NULL,
    status TEXT NOT NULL,
    error TEXT,
    updated REAL NOT NULL,
    PRIMARY KEY (run, task, number)
);
CREATE TABLE IF NOT EXISTS events (
    seq INTEGER PRIMARY KEY,
    run TEXT NOT NULL REFERENCES runs(id),
    time REAL NOT NULL,
    event TEXT NOT NULL,
    body TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS attempt_history ON attempts(agent, updated);
CREATE INDEX IF NOT EXISTS run_events ON events(run, seq);
CREATE TABLE IF NOT EXISTS dashboard_settings (
    name TEXT PRIMARY KEY,
    body TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS attempt_assignments (
    run TEXT NOT NULL,
    task TEXT NOT NULL,
    number INTEGER NOT NULL,
    identity TEXT NOT NULL,
    PRIMARY KEY (run, task, number),
    FOREIGN KEY (run, task, number) REFERENCES attempts(run, task, number)
);
CREATE TABLE IF NOT EXISTS model_usage (
    id INTEGER PRIMARY KEY,
    provider TEXT NOT NULL,
    model TEXT NOT NULL,
    time REAL NOT NULL,
    requests INTEGER NOT NULL,
    finished INTEGER NOT NULL DEFAULT 0,
    retry_until REAL NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS model_usage_target ON model_usage(provider, model, time);
CREATE TABLE IF NOT EXISTS model_benchmarks (target TEXT PRIMARY KEY, body TEXT NOT NULL);
"""


class Store:
    def __init__(self, root: Path) -> None:
        self.root = root.resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(self.root / "experiments.sqlite3", timeout=10)
        self.db.row_factory = sqlite3.Row
        try:
            self.db.execute("PRAGMA foreign_keys=ON")
            if self.db.execute("PRAGMA user_version").fetchone()[0] < 2:
                with (self.root / "schema.lock").open("a") as lock:
                    fcntl.flock(lock, fcntl.LOCK_EX)
                    if self.db.execute("PRAGMA user_version").fetchone()[0] < 2:
                        if self.db.execute("PRAGMA journal_mode").fetchone()[0] != "wal":
                            self.db.execute("PRAGMA journal_mode=WAL")
                        self.db.executescript("BEGIN IMMEDIATE;\n" + SCHEMA + "\nPRAGMA user_version=2;\nCOMMIT;")
        except BaseException:
            self.db.close()
            raise

    def close(self) -> None:
        self.db.close()

    @contextmanager
    def lock(self, run: str):
        self.run(run)
        location = self.root / run
        location.mkdir(exist_ok=True)
        with (location / "run.lock").open("a") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise SwarmError(f"Run {run} is already active") from exc
            yield location

    def add_run(self, run: str, spec: dict, config: dict, fixture: bool) -> None:
        with self.db:
            self.db.execute(
                "INSERT INTO runs VALUES (?, ?, ?, ?, ?, 'pending', NULL)",
                (run, time.time(), fixture, canonical(spec), canonical(config)),
            )
            self._event(run, "run_created", {"fixture": fixture})

    def run(self, run: str) -> dict:
        row = self.db.execute("SELECT * FROM runs WHERE id = ?", (run,)).fetchone()
        require(row is not None, f"Unknown run: {run}")
        return {**row, "spec": json.loads(row["spec"]), "config": json.loads(row["config"])}

    def history(self) -> list[dict]:
        rows = self.db.execute("SELECT id, created, status, error FROM runs ORDER BY created DESC, id")
        return [dict(row) for row in rows]

    def run_summaries(self) -> list[dict]:
        rows = self.db.execute(
            "SELECT id, created, status, error, spec, config FROM runs ORDER BY created DESC, id"
        )
        return [{**row, "spec": json.loads(row["spec"]), "config": json.loads(row["config"])} for row in rows]

    def is_active(self, run: str) -> bool:
        try:
            with (self.root / run / "run.lock").open("r") as lock:
                fcntl.flock(lock, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except FileNotFoundError:
            return False
        except BlockingIOError:
            return True
        return False

    def setting(self, name: str):
        row = self.db.execute("SELECT body FROM dashboard_settings WHERE name = ?", (name,)).fetchone()
        return json.loads(row["body"]) if row else None

    def save_setting(self, name: str, body) -> None:
        with self.db:
            self.db.execute("INSERT OR REPLACE INTO dashboard_settings VALUES (?, ?)", (name, canonical(body)))

    def set_status(self, run: str, status: str, error: str | None = None) -> None:
        with self.db:
            self.db.execute("UPDATE runs SET status = ?, error = ? WHERE id = ?", (status, error, run))
            self._event(run, "run_" + status, {"error": error} if error else {})

    def checkpoint(self, run: str, name: str):
        row = self.db.execute("SELECT body FROM checkpoints WHERE run = ? AND name = ?", (run, name)).fetchone()
        return json.loads(row["body"]) if row else None

    def save(self, run: str, name: str, body) -> None:
        with self.db:
            self._save(run, name, body)

    def _save(self, run: str, name: str, body) -> None:
        self.db.execute("INSERT INTO checkpoints VALUES (?, ?, ?)", (run, name, canonical(body)))
        self._event(run, "checkpoint_saved", {"name": name})

    def attempts(self, run: str) -> list[dict]:
        rows = self.db.execute(
            "SELECT task, number, agent, workspace, status, error, updated, identity FROM attempts "
            "LEFT JOIN attempt_assignments USING (run, task, number) WHERE run = ? ORDER BY task, number", (run,),
        )
        return [{**row, "identity": json.loads(row["identity"]) if row["identity"] else None} for row in rows]

    def model_quota(self, worker: dict) -> dict:
        now = time.time()
        recent, daily, retry_until = self.db.execute(
            "SELECT COALESCE(SUM(CASE WHEN time > ? OR (finished = 0 AND time > ?) THEN requests END), 0), "
            "COALESCE(SUM(requests), 0), COALESCE(MAX(retry_until), 0) FROM model_usage "
            "WHERE provider = ? AND model = ? AND time > ?",
            (now - 60, now - 240, worker["provider"], worker["model"], now - 86400),
        ).fetchone()
        return {
            "minute_used": recent, "day_used": daily, "rpm": worker.get("rpm"), "rpd": worker.get("rpd"),
            "retry_until": retry_until,
        }

    def provider_quota(self, provider: str, now: float) -> tuple[int, int, int]:
        return tuple(self.db.execute(
            "SELECT COALESCE(SUM(CASE WHEN time > ? OR (finished = 0 AND time > ?) THEN requests END), 0), "
            "COALESCE(SUM(requests), 0), COALESCE(SUM(finished = 0 AND time > ?), 0) "
            "FROM model_usage WHERE provider = ? AND time > ?",
            (now - 60, now - 600, now - 600, provider, now - 86400),
        ).fetchone())

    def available_model_slots(self, worker: dict) -> tuple[int, int] | None:
        now = time.time()
        quota = self.model_quota(worker)
        minute, day, active = self.provider_quota(worker["provider"], now)
        blocked = (quota["retry_until"] > now or
                   (quota["rpm"] is not None and quota["minute_used"] >= quota["rpm"]) or
                   (quota["rpd"] is not None and quota["day_used"] >= quota["rpd"]))
        if blocked:
            return None
        limit = worker.get("provider_concurrency", 1) - active
        limit = min(limit, worker.get("provider_rpm", minute + limit) - minute,
                    worker.get("provider_rpd", day + limit) - day)
        if limit <= 0:
            return None
        model_active = self.db.execute(
            "SELECT COUNT(*) FROM model_usage WHERE provider = ? AND model = ? AND finished = 0 AND time > ?",
            (worker["provider"], worker["model"], now - 600),
        ).fetchone()[0]
        slots = worker.get("concurrency", 1) - model_active
        return (slots, limit) if slots > 0 else None

    def reserve_model(self, worker: dict, desired: int, *, minimum: int = 1,
                      machine_capacity: int | None = None) -> tuple[int, int] | None:
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            now = time.time()
            # Ignore abandoned reservations after the executable and gateway timeouts have elapsed.
            active = self.db.execute(
                "SELECT COUNT(*), COALESCE(SUM(provider = ?), 0) FROM model_usage WHERE finished = 0 AND time > ?",
                (worker["provider"], now - 600),
            ).fetchone()
            if (active[1] >= worker.get("provider_concurrency", 1)
                    or (machine_capacity is not None and active[0] >= machine_capacity)):
                return None
            quota = self.model_quota(worker)
            if quota["retry_until"] > now:
                return None
            rpm = quota["rpm"]
            rpd = quota["rpd"]
            room = min(desired, rpm - quota["minute_used"] if rpm else desired,
                       rpd - quota["day_used"] if rpd else desired)
            if worker.get("provider_rpm") or worker.get("provider_rpd"):
                minute, day, _ = self.provider_quota(worker["provider"], now)
                if worker.get("provider_rpm"):
                    room = min(room, worker["provider_rpm"] - minute)
                if worker.get("provider_rpd"):
                    room = min(room, worker["provider_rpd"] - day)
            if room < minimum:
                return None
            row = self.db.execute(
                "INSERT INTO model_usage (provider, model, time, requests) VALUES (?, ?, ?, ?)",
                (worker["provider"], worker["model"], now, room),
            )
            return row.lastrowid, room

    def finish_model(self, reservation: int, calls: int | None, retry_after: int = 0) -> None:
        now = time.time()
        with self.db:
            self.db.execute(
                "UPDATE model_usage SET time = ?, requests = MIN(requests, COALESCE(?, requests)), "
                "finished = 1, retry_until = ? WHERE id = ?",
                (now, calls, now + retry_after, reservation),
            )

    def save_benchmark(self, target: str, record: dict) -> None:
        with self.db:
            self.db.execute("INSERT OR REPLACE INTO model_benchmarks VALUES (?, ?)", (target, canonical(record)))

    def benchmarks(self) -> dict:
        return {key: json.loads(body) for key, body in self.db.execute("SELECT target, body FROM model_benchmarks")}

    def model_telemetry(self) -> dict:
        recent = {}
        rows = self.db.execute(
            "SELECT body FROM events WHERE event = 'gateway_call' ORDER BY seq DESC LIMIT 2000"
        )
        for row in rows:
            call = json.loads(row["body"])
            key = (call["gateway"], call["provider"], call["model"])
            status = recent.setdefault(key, {})
            if call["quota"] and "quota" not in status:
                status["quota"] = call["quota"]
            if call["status"] != "passed" and "failure" not in status:
                status["failure"] = (f"HTTP {call['http_status']}" if call.get("http_status")
                                     else call.get("error", call["status"]))
        return recent

    def reliability(self) -> dict[str, tuple[int, int, float]]:
        rows = self.db.execute(
            "SELECT agent, SUM(status = 'passed'), COUNT(*), MAX(CASE WHEN status = 'unavailable' "
            "THEN updated ELSE 0 END) FROM attempts WHERE status IN ('passed', 'failed', 'unavailable') GROUP BY agent"
        )
        return {agent: (passed, total, unavailable) for agent, passed, total, unavailable in rows}

    def start_attempt(
        self, run: str, task: str, number: int, agent: dict, path: Path, previous: dict | None = None,
    ) -> None:
        relative = path.relative_to(self.root / run).as_posix()
        with self.db:
            self.db.execute(
                "INSERT INTO attempts VALUES (?, ?, ?, ?, ?, 'running', NULL, ?)",
                (run, task, number, agent["id"], relative, time.time()),
            )
            target = assignment(agent) or agent.get("supervisor_identity")
            if target:
                self.db.execute("INSERT INTO attempt_assignments VALUES (?, ?, ?, ?)",
                                (run, task, number, canonical(target)))
            if previous and previous["agent"] != agent["id"]:
                self._event(run, "worker_failover", {
                    "task": task, "attempt": number, "from_agent": previous["agent"], "to_agent": agent["id"],
                    "from_identity": previous["identity"], "to_identity": target, "reason": previous["error"],
                })
            self._event(run, "attempt_started", {
                "task": task, "attempt": number, "agent": agent["id"], "workspace": relative,
                "route": agent.get("route"), "identity": target,
            })

    def finish_attempt(
        self, run: str, task: str, number: int, status: str,
        error: str | None = None, result: dict | None = None, audit: list | None = None, *, output_key: str | None = None,
    ) -> None:
        with self.db:
            self.db.execute(
                "UPDATE attempts SET status = ?, error = ?, updated = ? WHERE run = ? AND task = ? AND number = ?",
                (status, error, time.time(), run, task, number),
            )
            for name, details in audit or ():
                self._event(run, name, {"task": task, "attempt": number, **details})
            if result is not None:
                self._save(run, f"output:{output_key or task}", result)
            self._event(run, "attempt_" + status, {"task": task, "attempt": number, "error": error})

    def recover(self, run: str) -> None:
        for attempt in self.attempts(run):
            if attempt["status"] == "running":
                self.finish_attempt(run, attempt["task"], attempt["number"], "interrupted", "Previous process exited")

    def event(self, run: str, name: str, body: dict) -> None:
        with self.db:
            self._event(run, name, body)

    def _event(self, run: str, name: str, body: dict) -> None:
        self.db.execute(
            "INSERT INTO events (run, time, event, body) VALUES (?, ?, ?, ?)",
            (run, time.time(), name, canonical(body)),
        )

    def events(self, run: str, *, after: int = 0, limit: int = -1):
        self.run(run)
        rows = self.db.execute(
            "SELECT * FROM events WHERE run = ? AND seq > ? ORDER BY seq LIMIT ?", (run, after, limit),
        )
        for row in rows:
            yield {"seq": row["seq"], "run": row["run"], "time": row["time"], "event": row["event"],
                   **json.loads(row["body"])}

    def execution_source(self, run: str, config: dict) -> str:
        campaign = self.run(run)["spec"].get("campaign")
        if campaign:
            if campaign["origin"] == "historical":
                return "historical"
            if any(self.checkpoint(run, f"output:{stage}") is not None
                   for stage in ("plan", "candidate", "objection", "claude-plan", "codex-plan")):
                return "live"
            return "unverified"
        gateways = config.get("gateways", {})
        if any(gateway["kind"] not in ("omniroute", "freellmapi", "aihorde", "managed") for gateway in gateways.values()):
            return "historical_local"
        if not config["supervisors"] and not any("route" in worker for worker in config["workers"]):
            return "mock"
        if any(self.checkpoint(run, f"plan:{label}") is not None for label in config["supervisors"]):
            return "live"
        for row in self.db.execute("SELECT body FROM events WHERE run = ? AND event = 'gateway_call'", (run,)):
            call = json.loads(row["body"])
            if (call.get("observed") and call["status"] == "passed" and call.get("gateway") in gateways
                    and not gateways[call["gateway"]].get("simulation")):
                return "live"
        if gateways and all(gateway.get("simulation") for gateway in gateways.values()):
            return "simulated"
        return "unverified"

    def run_metrics(self, run: str) -> dict:
        rows = self.db.execute(
            "SELECT event, time, body FROM events WHERE run = ? AND event IN "
            "('run_running', 'run_succeeded', 'run_failed', 'run_blocked', 'gateway_call', 'attempt_started') ORDER BY seq", (run,),
        )
        started, ended = None, None
        calls = failures = tokens = retries = 0
        intervals, providers, models = [], set(), set()
        for row in rows:
            event = row["event"]
            if event == "run_running":
                started = started if started is not None else row["time"]
                ended = None
            elif event in ("run_succeeded", "run_failed", "run_blocked"):
                ended = row["time"]
            else:
                body = json.loads(row["body"])
                if event == "gateway_call":
                    calls += 1
                    failures += body["status"] != "passed"
                    tokens += body.get("usage", {}).get("total_tokens", 0)
                    if body["status"] == "passed" and body.get("observed"):
                        providers.add(body["provider"])
                        models.add(body["model"])
                        if "started_at" in body and "ended_at" in body and body["ended_at"] > body["started_at"]:
                            intervals.extend(((body["started_at"], 1), (body["ended_at"], -1)))
                elif body["attempt"] > 1:
                    retries += 1
        peak = active = 0
        for _, delta in sorted(intervals):
            active += delta
            peak = max(peak, active)
        return {"calls": calls, "failed_calls": failures, "reported_tokens": tokens, "retries": retries,
                "peak_verified_api_concurrency": peak, "providers": sorted(providers), "models": sorted(models),
                "elapsed_seconds": round(ended - started, 2) if started is not None and ended is not None else None}
