"""Optional, bounded CPU experiments behind the independent topic gate."""

import json

from . import campaign as c
from .model import SwarmError, canonical, require
from .tournament import _decode, _remote
from .verification.sandbox import Sandbox

RUNNER = """import json
import sys
from solution import solve

cases = json.load(sys.stdin)
print(json.dumps([solve(case) for case in cases], allow_nan=False, separators=(",", ":")))
"""
DESIGN_FIELDS = ["contract", "baseline", "cases", "threshold"]
SOURCE_FIELDS = ["source"]


def _source(value):
    require(isinstance(value, str) and 10 <= len(value) <= 8000, "Python artifact exceeds its bounds")
    try:
        compile(value, "solution.py", "exec")
    except (SyntaxError, ValueError) as exc:
        raise SwarmError("Generated implementation failed Python syntax checks") from exc
    return value


def _validate_design(value):
    require(isinstance(value["contract"], str) and 25 <= len(value["contract"]) <= 1600,
            "Design needs a bounded, executable input/output contract")
    _source(value["baseline"])
    cases = value["cases"]
    require(isinstance(cases, list) and 5 <= len(cases) <= 32
            and all(isinstance(row, dict) and row.keys() == {"input", "expected"} for row in cases),
            "Provide 5–32 independent cases with inputs and expected JSON values")
    require(len({canonical(row["input"]) for row in cases}) == len(cases) and len(canonical(cases)) <= 6000,
            "Cases must be distinct and bounded")
    require(type(value["threshold"]) in (int, float) and 0 < value["threshold"] <= 1,
            "Design must propose a lower-than-baseline proxy cost threshold")
    return value


def _checked_run(sandbox, source, inputs, seed):
    reply = sandbox.run_python({"run.py": RUNNER, "solution.py": _source(source)}, "run.py",
                               stdin=canonical(inputs), hashseed=str(seed), timeout=8)
    require(reply.returncode == 0 and not reply.violations and not reply.timed_out,
            "Isolated execution failed or violated its resource policy")
    try:
        values = json.loads(reply.stdout)
    except (TypeError, ValueError) as exc:
        raise SwarmError("Experiment returned invalid JSON") from exc
    require(isinstance(values, list) and len(values) == len(inputs) and
            all(isinstance(value, dict) and set(value) == {"answer", "cost"}
                and type(value["cost"]) is int and 0 <= value["cost"] <= 10**9 for value in values),
            "Experiment output did not satisfy the answer/cost contract")
    return values


def compare(game):
    plan = _validate_design(game.read("design"))
    implementation = game.read("implementation")["source"]
    image = game.config.get("experiment_image")
    require(isinstance(image, str) and image.startswith("sha256:"), "A pinned verifier image is required")
    sandbox = Sandbox(docker=game.docker, image=image)
    cases = plan["cases"]
    inputs = [case["input"] for case in cases]
    expected = [case["expected"] for case in cases]
    pairs = []
    for seed in (0, 73):
        baseline = _checked_run(sandbox, plan["baseline"], inputs, seed)
        observed = _checked_run(sandbox, implementation, inputs, seed)
        pairs.append([baseline, observed])
    require(pairs[0] == pairs[1], "Paired CPU evaluation was not reproduced under a second hash seed")
    baseline, observed = pairs[0]
    require([row["answer"] for row in baseline] == expected, "Independent baseline failed its frozen answer cases")
    mismatches = [i for i, (row, wanted) in enumerate(zip(observed, expected, strict=True))
                  if row["answer"] != wanted]
    base_cost = sum(row["cost"] for row in baseline)
    proposed_cost = sum(row["cost"] for row in observed)
    return {"cases": len(cases), "mismatches": mismatches, "replayed": True, "passed": not mismatches,
            "baseline_reported_cost": base_cost, "candidate_reported_cost": proposed_cost,
            "reported_cost_gate": bool(base_cost and proposed_cost / base_cost <= plan["threshold"]),
            "cost_scope": "Algorithm-reported proxy counts; no timing or speedup claim",
            "environment": {"isolation": "container", "image": image}}


def execute(game, step, work, worker):
    kind = step["kind"]
    selected = game.read("select")["selection"]
    if not selected:
        raise c.Blocked("Neither a shared experimental recommendation nor novelty clearance is available")
    if kind == "algorithm_design":
        chosen = next(row for row in game.read("select")["ranked"] if row["lane"] == selected)
        prompt = ("Design a CPU-only micro-falsifier. Choose a real small subproblem of the proposal. "
                  "Python standard library only, no model inference, network or downloads. Supply an independent "
                  "exact baseline solve(x) returning an answer and integer cost. Provide at least five distinct cases "
                  "with input and expected answer including two edge cases, and a cost ratio threshold. "
                  'Return only bounded JSON {"contract":"...", "baseline":"Python source", "cases":'
                  '[{"input":0,"expected":0}], "threshold":0.9}. Define what the cost proxy counts.\n'
                  + canonical({"proposal": chosen["idea"], "review": chosen["review"]}))
        value = _validate_design(_decode(c._native(step["owner"], game.docker, work, prompt), DESIGN_FIELDS))
        return c.result(value, "experiment-design.json", value)
    if kind == "implementation":
        plan = game.read("design")
        prompt = ('Implement solve(x) in bounded Python 3 standard library. Return one JSON object with key "source". '
                  'Each solve call must return {"answer": JSON value, "cost": nonnegative integer proxy count}. '
                  "Follow the contract. Explicitly avoid model inference, subprocesses, downloads, networking, and file I/O. "
                  "Test case answers and baseline source are withheld.\n" + plan["contract"])
        text = _remote(game.store, game.run, step["id"], worker, game.config["gateways"][worker["gateway"]], prompt)
        value = {"source": _source(_decode(text, SOURCE_FIELDS)["source"])}
        return c.output(value, **{"candidate.py": value["source"]})
    if kind in ("cpu_experiment", "verification"):
        value = compare(game)
        if kind == "verification":
            require(value == game.read("experiment"), "Independent fresh replay disagreed with the first experiment")
        return c.result(value, step["id"] + ".json", value)
    require(kind == "publication", "Unknown downstream campaign step")
    verified = game.read("verification")
    note = c._native(step["owner"], game.docker, work,
                     "Assess publication readiness on these exact bounded results. Identify failed cases and "
                     "source/benchmark limitations. State the next practical test in fewer than 180 words. "
                     "Treat algorithm-reported proxy costs as exploratory.\n" + canonical(verified))
    assessment = {"decision": "research prototype" if verified["passed"] else "falsified on frozen test cases",
                  "assessment": note, "verification": verified}
    return c.output(assessment, **{"publication-assessment.md": "# Publication assessment\n\n" + note + "\n"})
