"""Read-only JSON views of the verification store for the dashboard.

Routes (all GET), relative to the dashboard state directory (`<state>/verification` holds the store):

    /api/verification                      index, aggregate counts, and the last suite result when one was saved
    /api/verification/runs/<id>            the complete run record (rounds, reports, decision, summary)
    /api/verification/runs/<id>/artifact   the stored input artifact of a non-code evaluation
    /api/verification/runs/<id>/replay     the replay material of a code run (cases, candidate files)

Nothing here writes, executes untrusted code or calls a model.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

from ..model import SwarmError
from .store import ID, ReportStore

ROUTE = re.compile(r"/api/verification/runs/([^/]+)(?:/(artifact|replay))?")


def aggregate(runs: list[dict]) -> dict:
    """Headline numbers across stored runs. `verified` counts only runs the supervisor decided from evidence."""
    status = {"verified": 0, "rejected": 0, "inconclusive": 0}
    totals = {"tests_passed": 0, "tests_failed": 0, "counterexamples": 0, "unresolved_claims": 0, "disagreements": 0}
    reproducibility: dict[str, int] = {}
    for run in runs:
        summary = run["summary"]
        status[summary["status"]] = status.get(summary["status"], 0) + 1
        totals["tests_passed"] += summary["tests_passed"]
        totals["tests_failed"] += summary["tests_failed"]
        totals["counterexamples"] += summary["counterexamples"]
        totals["unresolved_claims"] += len(summary.get("unresolved_claims", []))
        totals["disagreements"] += len(summary.get("disagreements", []))
        for state in summary.get("reproducibility", []):
            reproducibility[state] = reproducibility.get(state, 0) + 1
    return {"runs": len(runs), "status": status, **totals, "reproducibility": reproducibility}


def _suite(root: Path) -> dict | None:
    path = root / "suite.json"
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError):
        return None
    return {key: data.get(key) for key in ("full", "systems", "model_approval", "misses", "false_alarms", "status_mismatches")}


def handle(state_root: Path | str, path: str) -> dict:
    root = Path(state_root) / "verification"
    store = ReportStore(root)
    if path == "/api/verification":
        runs = store.list()
        return {"runs": runs, "aggregate": aggregate(runs), "suite": _suite(root)}
    match = ROUTE.fullmatch(path)
    if not match or not ID.fullmatch(match.group(1)):
        raise LookupError("Unknown verification route")
    run_id, part = match.groups()
    record = store.get(run_id)          # raises SwarmError when missing
    if part is None:
        return record
    base = root / "runs" / run_id
    target = base / ("replay.json" if part == "replay" else "artifacts/artifact.json")
    if not target.is_file():
        raise SwarmError(f"No {part} stored for {run_id}")
    return json.loads(target.read_text())
