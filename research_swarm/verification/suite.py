"""Adversarial benchmark: measure how often the pipeline catches flawed work and how often it flags valid work.

Units
    * code: every `Problem` contributes its correct implementations (controls) and its subtly buggy ones (flawed). Every
      buggy implementation passes the published examples.
    * science: every `SciCase` is a flawed or valid math / statistics / benchmark / reproduction / claim / reference artifact.

Systems compared on the code units
    full             all strategies (examples, edge, challenge, random, adversarial, exhaustive, oracle, properties)
    examples-only    the published examples only (what a model's own "it passes the examples" amounts to)
    random-only      examples plus seeded random inputs
    adversarial-only examples, edge cases and adversarial inputs, no uniform random inputs
    model-approval   accepts every artifact (a reviewer that approves everything)

Metrics (per split and per category)
    detection rate     flawed units the system did not mark verified            (true-positive rate)
    false-alarm rate   valid units the system did not mark verified             (false-positive rate)
    exact-status       units whose status equals the expected status
    code recall        flawed science units where every required finding code appeared
    false-verified     flawed units the system marked verified                  (the failure that matters most)
"""

from __future__ import annotations

import json
import time
from collections import defaultdict
from pathlib import Path

from .cases.code_problems import Problem, problems
from .cases.scientific_cases import SciCase, materialise, scientific_cases
from .code_check import CodeVerifier, Implementation
from .sandbox import Sandbox
from .store import ReportStore
from .workflow import evaluate_artifact

CODE_SYSTEMS = {
    "full": ("examples", "edge", "regression", "challenge", "random", "adversarial", "exhaustive"),
    "examples-only": ("examples",),
    "random-only": ("examples", "random"),
    "adversarial-only": ("examples", "edge", "adversarial"),
}


def _row(unit: str, split: str, category: str, flawed: bool, expected: str, system: str, report: dict, seconds: float,
         codes: tuple[str, ...] = (), kind: str = "") -> dict:
    found = {f["code"] for f in report["findings"]}
    status = report["status"]
    return {
        "unit": unit, "split": split, "category": category, "kind": kind, "system": system, "flawed": flawed, "expected": expected,
        "status": status, "not_verified": status != "verified", "rejected": status == "rejected", "exact": status == expected,
        "required_codes": list(codes), "found_codes": sorted(found),
        "codes_ok": (not codes) or any(c in found for c in codes) if len(codes) > 1 else all(c in found for c in codes),
        "counterexamples": len(report["counterexamples"]), "assurance": report["assurance"], "seconds": round(seconds, 3),
    }


def run_code(split: str | None, sandbox: Sandbox, systems: dict | None = None, only: set[str] | None = None) -> list[dict]:
    verifier = CodeVerifier(sandbox)
    rows = []
    for problem in problems(split):
        if only and problem.id not in only:
            continue
        units = [(f"{problem.id}/{name}", False, "verified", source) for name, source in problem.correct.items()]
        units += [(f"{problem.id}/{bug.name}", True, "rejected", bug.source) for bug in problem.buggy]
        for unit, flawed, expected, source in units:
            impl = Implementation(unit.split("/")[1], {"solution.py": source}, function=problem.function)
            for system, strategies in (systems or CODE_SYSTEMS).items():
                started = time.time()
                report, _ = verifier.verify(problem.spec, impl, strategies=strategies)
                rows.append(_row(unit, problem.split, "code", flawed, expected, system, report, time.time() - started, kind="code"))
    return rows


def run_science(split: str | None, sandbox: Sandbox, store: ReportStore | None = None, only: set[str] | None = None) -> list[dict]:
    rows = []
    for case in scientific_cases(split):
        if only and case.id not in only:
            continue
        artifact = materialise(case, sandbox)
        started = time.time()
        record = evaluate_artifact(artifact, sandbox, title=f"{case.flaw if case.flawed else 'valid control'}: {case.id}")
        record.update(group=f"suite-{case.split}", expected=case.expected)
        report = record["reports"][0]
        if store:
            store.save_evaluation(record, {"artifact": artifact})
        rows.append(_row(case.id, case.split, case.category, case.flawed, case.expected, "full", report, time.time() - started,
                         case.codes, kind=artifact["kind"]))
    return rows


def _rate(numerator: int, denominator: int) -> float | None:
    return round(numerator / denominator, 4) if denominator else None


def metrics(rows: list[dict], flag: str = "not_verified") -> dict:
    """`flag` selects what counts as a detection: `not_verified` (default) or `rejected`."""
    flawed = [r for r in rows if r["flawed"]]
    valid = [r for r in rows if not r["flawed"]]
    detected = sum(1 for r in flawed if r[flag])
    false_alarms = sum(1 for r in valid if r[flag])
    with_codes = [r for r in flawed if r["required_codes"]]
    return {
        "units": len(rows), "flawed": len(flawed), "valid": len(valid),
        "detection_rate": _rate(detected, len(flawed)), "false_verified": len(flawed) - detected,
        "false_alarm_rate": _rate(false_alarms, len(valid)), "false_alarms": false_alarms,
        "exact_status_rate": _rate(sum(1 for r in rows if r["exact"]), len(rows)),
        "code_recall": _rate(sum(1 for r in with_codes if r["codes_ok"]), len(with_codes)) if with_codes else None,
        "counterexample_rate": _rate(sum(1 for r in flawed if r["counterexamples"] and r["rejected"]),
                                     sum(1 for r in flawed if r["rejected"])) if any(r["rejected"] for r in flawed) else None,
    }


def breakdown(rows: list[dict], flag: str = "not_verified") -> dict:
    out: dict = {}
    for split in sorted({r["split"] for r in rows}) + ["all"]:
        subset = [r for r in rows if split in ("all", r["split"])]
        out[split] = {"overall": metrics(subset, flag)}
        for category in sorted({r["category"] for r in subset}):
            out[split][category] = metrics([r for r in subset if r["category"] == category], flag)
    return out


def model_approval_baseline(rows: list[dict]) -> dict:
    """A reviewer that approves everything never marks anything non-verified, whatever the evidence."""
    unique = {(r["unit"], r["flawed"], r["split"], r["category"]) for r in rows if r["system"] == "full"}
    flawed = sum(1 for u in unique if u[1])
    return {"units": len(unique), "flawed": flawed, "detection_rate": 0.0, "false_verified": flawed, "false_alarm_rate": 0.0}


def run_suite(splits=("dev", "heldout"), out: Path | str | None = None, sandbox: Sandbox | None = None,
              systems: dict | None = None, progress=None) -> dict:
    sandbox = sandbox or Sandbox()
    store = ReportStore(Path(out) / "verification") if out else None
    rows: list[dict] = []
    for split in splits:
        if progress:
            progress(f"code problems ({split})")
        rows += run_code(split, sandbox, systems)
        if progress:
            progress(f"scientific artifacts ({split})")
        rows += run_science(split, sandbox, store)
    full = [r for r in rows if r["system"] == "full"]
    result = {
        "schema": "research-swarm.verification-suite/v1",
        "sandbox": sandbox.describe() if hasattr(sandbox, "describe") else None,
        "systems": {name: breakdown([r for r in rows if r["system"] == name and r["category"] == "code"], "rejected")
                    for name in (systems or CODE_SYSTEMS)},
        "full": breakdown(full), "full_rejected_only": breakdown(full, "rejected"),
        "model_approval": model_approval_baseline(rows),
        "misses": [r for r in full if r["flawed"] and not r["not_verified"]],
        "false_alarms": [r for r in full if not r["flawed"] and r["not_verified"]],
        "status_mismatches": [r for r in full if not r["exact"]],
        "rows": rows,
    }
    if out:
        path = Path(out) / "suite.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(result, indent=2, sort_keys=True) + "\n")
    return result


def _pct(value) -> str:
    return "  n/a" if value is None else f"{100 * value:5.1f}%"


def format_report(result: dict) -> str:
    lines = ["Detection by split and category (full pipeline; a unit is detected when it is not marked verified)", "",
             f"{'split':8} {'category':16} {'flawed':>6} {'valid':>5} {'detect':>7} {'false-verified':>14} {'false-alarm':>11} "
             f"{'exact':>7} {'code-recall':>11}"]
    for split, groups in result["full"].items():
        for category, m in groups.items():
            lines.append(f"{split:8} {category:16} {m['flawed']:6} {m['valid']:5} {_pct(m['detection_rate']):>7} {m['false_verified']:14} "
                         f"{_pct(m['false_alarm_rate']):>11} {_pct(m['exact_status_rate']):>7} {_pct(m['code_recall']):>11}")
    lines += ["", "Code units: strategy comparison (detection = rejected)", "",
              f"{'system':18} {'split':8} {'flawed':>6} {'detect':>7} {'false-alarm':>11}"]
    for system, splits in result["systems"].items():
        for split in ("dev", "heldout", "all"):
            m = splits.get(split, {}).get("code")
            if m:
                lines.append(f"{system:18} {split:8} {m['flawed']:6} {_pct(m['detection_rate']):>7} {_pct(m['false_alarm_rate']):>11}")
    approval = result["model_approval"]
    lines.append(f"{'model-approval':18} {'all':8} {approval['flawed']:6} {_pct(approval['detection_rate']):>7} "
                 f"{_pct(approval['false_alarm_rate']):>11}")
    for key, title in (("misses", "Flawed units marked verified"), ("false_alarms", "Valid units not marked verified"),
                       ("status_mismatches", "Units whose status differs from the expectation")):
        lines += ["", f"{title}: {len(result[key])}"]
        lines += [f"  {r['unit']} ({r['split']}): expected {r['expected']}, got {r['status']} {r['found_codes']}" for r in result[key]]
    return "\n".join(lines)


def main(out: str | None = None, splits=("dev", "heldout")) -> int:
    result = run_suite(splits, out, progress=lambda message: print(f"... {message}", flush=True))
    print(format_report(result))
    return 0
