"""SQLite experiment history, with a process lock for each active run."""

import fcntl
import json
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path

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
"""


class Store:
    def __init__(self, root: Path) -> None:
        self.root = root.resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(self.root / "experiments.sqlite3", timeout=10)
        self.db.row_factory = sqlite3.Row
        try:
            self.db.execute("PRAGMA foreign_keys=ON")
            if self.db.execute("PRAGMA user_version").fetchone()[0] == 0:
                with (self.root / "schema.lock").open("a") as lock:
                    fcntl.flock(lock, fcntl.LOCK_EX)
                    if self.db.execute("PRAGMA user_version").fetchone()[0] == 0:
                        if self.db.execute("PRAGMA journal_mode").fetchone()[0] != "wal":
                            self.db.execute("PRAGMA journal_mode=WAL")
                        self.db.executescript("BEGIN IMMEDIATE;\n" + SCHEMA + "\nPRAGMA user_version=1;\nCOMMIT;")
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
            "SELECT task, number, agent, workspace, status, error, updated "
            "FROM attempts WHERE run = ? ORDER BY task, number", (run,),
        )
        return [dict(row) for row in rows]

    def reliability(self) -> dict[str, tuple[int, int, float]]:
        rows = self.db.execute(
            "SELECT agent, SUM(status = 'passed'), COUNT(*), MAX(CASE WHEN status = 'unavailable' "
            "THEN updated ELSE 0 END) FROM attempts WHERE status IN ('passed', 'failed', 'unavailable') GROUP BY agent"
        )
        return {agent: (passed, total, unavailable) for agent, passed, total, unavailable in rows}

    def start_attempt(self, run: str, task: str, number: int, agent: dict, path: Path) -> None:
        relative = path.relative_to(self.root / run).as_posix()
        with self.db:
            self.db.execute(
                "INSERT INTO attempts VALUES (?, ?, ?, ?, ?, 'running', NULL, ?)",
                (run, task, number, agent["id"], relative, time.time()),
            )
            self._event(run, "attempt_started", {
                "task": task, "attempt": number, "agent": agent["id"], "workspace": relative,
                "route": agent.get("route"),
            })

    def finish_attempt(
        self, run: str, task: str, number: int, status: str,
        error: str | None = None, result: dict | None = None, audit: list | None = None,
    ) -> None:
        with self.db:
            self.db.execute(
                "UPDATE attempts SET status = ?, error = ?, updated = ? WHERE run = ? AND task = ? AND number = ?",
                (status, error, time.time(), run, task, number),
            )
            for name, details in audit or ():
                self._event(run, name, {"task": task, "attempt": number, **details})
            if result is not None:
                self._save(run, f"output:{task}", result)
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
