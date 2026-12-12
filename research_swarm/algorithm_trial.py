"""A reproducible trial of independently generated algorithms and adversarial tests."""

import hashlib
import json
import time

from .model import SwarmError, canonical, digest, object_fields, require

OBJECTIVE = "Compare independent implementations of bounded sequence algorithms."
SLOTS = "algorithm-slots.json"
PROBLEMS = {
    "increasing": ("Return the length of the longest contiguous strictly increasing run. Return 0 for an empty list.",
                   "A wrong heuristic returns the number of distinct integers."),
    "alternating": ("Return the length of the longest contiguous run in which neighboring integers have different parity. "
                    "Return 0 for an empty list.", "A wrong heuristic returns the number of distinct integers."),
}
RULES = (
    'Return JSON only: {"source":"def solve(xs): ...", "tests":[{"input":[1,2],"expected":2}], '
    '"counterexample":[...]}. Include three distinct tests and an input that refutes the stated wrong heuristic. '
    "Numbers are integers from -100 through 100 and lists have up to 32 elements. Code uses only variables, "
    "for x in xs, if/else, return, +, -, %, comparisons, integer constants, and len/min/max/abs. "
    "For the counterexample, choose three different integers with no valid adjacent pair. "
    "Check every test's expected result manually. Use Python indentation. Do not import or define helpers."
)
BENCHMARK = ('Return a JSON object with keys "answer" and "source". For answer, give the number of adjacent unequal '
             'pairs in [1,1,2,0,0]. For source, implement def solve(xs): return the count of strictly positive '
             'integers. Use a variable initialized to zero, `for x in xs`, an if and return. '
             'Do not use calls, comprehensions, imports, or code fences. Return JSON only.')
BENCHMARK_VERSION = 2
TOOL_PROMPT = "Call record_integer with value 42. Do not print the number or answer in prose."
TOOL = {"type": "function", "function": {"name": "record_integer", "description": "Record an integer",
                                       "parameters": {"type": "object", "properties": {"value": {"type": "integer"}},
                                                      "required": ["value"], "additionalProperties": False}}}


def prompt(problem, revision=False):
    witness = ("For the witness, choose your own three distinct integers in decreasing order."
               if problem == "increasing" else
               "For the witness, choose your own three distinct integers that are all even.")
    repair = " Recheck the implementation and recalculate every expected test result before returning the revision." if revision else ""
    return PROBLEMS[problem][0] + " " + PROBLEMS[problem][1] + " " + RULES + " " + witness + repair


PUBLIC = {BENCHMARK, TOOL_PROMPT, *(prompt(problem, retry) for problem in PROBLEMS for retry in (False, True))}
PUBLIC_EVIDENCE = "\nIndependent counterexample (public trial data): "


def public_evidence(value):
    return (isinstance(value, dict) and value.keys() == {"input", "expected", "observed"}
            and isinstance(value["input"], list) and len(value["input"]) <= 32
            and all(type(x) is int and -100 <= x <= 100 for x in value["input"])
            and all(type(value[key]) is int and -100 <= value[key] <= 100 for key in ("expected", "observed")))


def is_public_prompt(value):
    if not isinstance(value, str):
        return False
    if value in PUBLIC:
        return True
    prefix, separator, evidence = value.partition(PUBLIC_EVIDENCE)
    if not separator or prefix not in {prompt(problem, True) for problem in PROBLEMS} or len(evidence) > 256:
        return False
    try:
        return public_evidence(json.loads(evidence))
    except (ValueError, RecursionError):
        return False


def matches(brief):
    return brief["objective"] == OBJECTIVE and SLOTS in brief["inputs"]


def spec(workers):
    require(2 <= len(workers) <= 16, "The algorithm trial needs two to sixteen measured worker routes")
    ids = [worker["id"] for worker in workers]
    require(len(ids) == len(set(ids)), "Assign each trial slot a distinct worker route")
    slots = {}
    for i, worker in enumerate(workers):
        name = f"candidate-{i + 1:02d}.json"
        problem = tuple(PROBLEMS)[(i // 2 if len(workers) >= 4 else i) % len(PROBLEMS)]
        # Try the pinned producer first. A separate eligible provider can take over after a failure.
        rest = sorted((other for other in workers if other["id"] != worker["id"]),
                      key=lambda other: other["provider"] == worker["provider"])
        slots[name] = {"problem": problem, "workers": [worker["id"], *(other["id"] for other in rest)]}
    return {"objective": OBJECTIVE, "outputs": list(slots), "inputs": {SLOTS: canonical(slots)}, "checks": [],
            "scientific_checks": [{"id": name.removesuffix(".json"), "kind": "bounded_algorithm",
                                   "problem": slot["problem"], "output": name}
                                  for name, slot in slots.items()]}


def plan(brief):
    slots = json.loads(brief["inputs"][SLOTS])
    return {"tasks": [{"id": name.removesuffix(".json"), "instruction": item["problem"], "outputs": [name],
                       "depends_on": [], "capability": "coding", "max_attempts": 3,
                       "worker_candidates": item["workers"]} for name, item in slots.items()]}


def decode(text):
    require(isinstance(text, str) and 0 < len(text) <= 12000, "Expected a bounded JSON completion")
    text = text.strip()
    if text.startswith("```json\n") and text.endswith("\n```"):
        text = text[8:-4]
    try:
        return json.loads(text)
    except (ValueError, RecursionError) as exc:
        raise SwarmError("Expected one JSON document in the completion") from exc


def produce(client, worker, task, audit, *, feedback=None):
    require(task["instruction"] in PROBLEMS, "The assignment must name a bounded algorithm puzzle")
    revision = task.get("revision") or feedback
    message = prompt(task["instruction"], bool(revision))
    if revision:
        evidence = task.get("revision", {}).get("evidence", {}).get("scientific", {}).get(task["id"])
        if worker["provider"] != "aihorde":
            message += "\nIndependent evidence from the preceding attempt: " + canonical(evidence or feedback)[:2000]
        elif evidence:
            for row in evidence["counterexamples"]:
                public = {key: row.get(key) for key in ("input", "expected", "observed")}
                if public_evidence(public):
                    message += PUBLIC_EVIDENCE + canonical(public)
                    break
    result = client.chat(worker, {"messages": [{"role": "user", "content": message}], "max_tokens": 1400}, audit)
    choice = result["choices"][0]
    response = choice.get("message") if isinstance(choice, dict) else None
    content = response.get("content") if isinstance(response, dict) else None
    obj = decode(content)
    fields = {"source", "tests", "counterexample"}
    require(isinstance(obj, dict) and fields <= obj.keys(), "Completion needs source, tests and one counterexample")
    try:
        return canonical({name: obj[name] for name in fields})
    except (ValueError, RecursionError) as exc:
        raise SwarmError("Algorithm completion contains invalid JSON values") from exc


def measurement_key(worker, gateway):
    from .pool import scope

    return "algorithm:" + scope(worker, gateway)


def measured(store, worker, gateway, *, records=None):
    records = store.benchmarks() if records is None else records
    record = records.get(measurement_key(worker, gateway))
    return record if record and time.time() - record["tested"] < 86400 else None


def benchmark(store, gateway, workers):
    from .gateways import adapter
    from .verification.algorithm_language import execute, parse

    client = adapter(gateway)
    for worker in workers:
        cached = measured(store, worker, gateway)
        if cached and (ready(cached) or cached.get("version") == BENCHMARK_VERSION and time.time() - cached["tested"] < 900):
            continue
        reservation = store.reserve_model(worker, 2)
        if not reservation:
            continue
        calls, errors = [], {}
        checks = dict.fromkeys(("coding", "reasoning", "structured_output", "tool_calling"), False)
        try:
            try:
                reply = client.chat(worker, {"messages": [{"role": "user", "content": BENCHMARK}],
                                             "max_tokens": 1400}, calls.append)
                value = decode(reply["choices"][0]["message"].get("content"))
                object_fields(value, {"answer", "source"}, set(), "benchmark response")
                checks["structured_output"] = True
                checks["reasoning"] = type(value["answer"]) is int and value["answer"] == 2
                program = parse(value["source"])
                cases = ([], [0], [-3, 0, 1, 7], [-1, -1], [3, 2, 3, 0])
                checks["coding"] = all(execute(program, xs) == sum(x > 0 for x in xs) for xs in cases)
            except (SwarmError, AttributeError, ValueError, KeyError, IndexError, TypeError) as exc:
                errors["solution"] = str(exc) if isinstance(exc, SwarmError) else "Unexpected benchmark response"
            if reservation[1] > 1 and calls and calls[-1]["status"] == "passed":
                try:
                    reply = client.chat(worker, {"messages": [{"role": "user", "content": TOOL_PROMPT}],
                                                 "tools": [TOOL], "max_tokens": 768}, calls.append)
                    tools = reply["choices"][0]["message"]["tool_calls"]
                    function = tools[0]["function"]
                    args = json.loads(function["arguments"])
                    checks["tool_calling"] = len(tools) == 1 and function["name"] == "record_integer" and args == {"value": 42}
                except (SwarmError, AttributeError, ValueError, KeyError, IndexError, TypeError) as exc:
                    errors["tool_calling"] = str(exc) if isinstance(exc, SwarmError) else "No valid tool call returned"
            else:
                errors["tool_calling"] = "Skipped because the model was unavailable or only one request slot remained"
        finally:
            retry = max((call["quota"].get("retry_after", 0) for call in calls), default=0)
            store.finish_model(reservation[0], len(calls), retry)
        store.save_benchmark(measurement_key(worker, gateway), {"version": BENCHMARK_VERSION, "tested": time.time(), "checks": checks,
                                                               "errors": errors, "calls": calls})


def ready(probe):
    return bool(probe and all(probe["checks"].get(key) for key in ("coding", "reasoning", "structured_output")))


def verify_recorded(store, runs):
    """Re-evaluate attributable live candidates from settled runs, including failed experiments."""
    from .verification.algorithm_check import assess
    from .verification.store import ReportStore
    from .verification.supervisor import AcceptancePolicy
    from .verification.workflow import evaluate_reports

    candidates, reports, artifacts = [], [], {}
    for run in sorted(set(runs)):
        record = store.run(run)
        require(matches(record["spec"]) and record["status"] in ("failed", "succeeded"),
                "Recorded evidence requires settled bounded algorithm trials")
        plan = store.checkpoint(run, "plan")
        if not plan:
            continue
        tasks = {task["id"]: task for task in plan["tasks"]}
        events = list(store.events(run))
        calls = {(event["task"], event["attempt"]): event for event in events
                 if event["event"] == "gateway_call" and event.get("task") and event["status"] == "passed"
                 and event.get("observed")}
        for checkpoint, attempt in zip(events, events[1:]):
            if checkpoint["event"] != "checkpoint_saved" or not checkpoint["name"].startswith("output:"):
                continue
            task_name = checkpoint["name"].split(":")[1]
            if attempt["event"] != "attempt_passed" or attempt["task"] != task_name:
                continue
            call = calls.get((task_name, attempt["attempt"]))
            gateway = record["config"]["gateways"].get(call["gateway"]) if call else None
            if not gateway or gateway.get("simulation"):
                continue
            actual = call["observed"]
            if actual["provider"] != call["provider"] or actual["model"] != call["model"]:
                continue
            task = tasks[task_name]
            filename = task["outputs"][0]
            value = store.checkpoint(run, checkpoint["name"])[filename]
            name = f"{run}-{task_name}-{attempt['attempt']}"
            report = assess(task["instruction"], name, value)
            reports.append(report)
            candidates.append({
                "source_run": run, "task": task_name, "attempt": attempt["attempt"], "problem": task["instruction"],
                "provider": actual["provider"], "model": actual["model"],
                "artifact_sha256": hashlib.sha256(value.encode()).hexdigest(),
                "scientific_status": report["status"], "artifact": name if report["status"] == "verified" else None,
            })
            if report["status"] == "verified":
                artifacts[name] = json.loads(value)

    accepted = [candidate for candidate in candidates if candidate["artifact"]]
    require({candidate["problem"] for candidate in accepted} == PROBLEMS.keys()
            and len({candidate["provider"] for candidate in accepted}) >= 2,
            "Recorded candidates must include verified solutions to both puzzles from at least two providers")
    report_id = "algorithm-evidence-" + digest(candidates)[:16]
    evidence = evaluate_reports(report_id, [report for report in reports if report["status"] == "verified"],
                                AcceptancePolicy(required_contracts=("code_correctness",)))
    evidence.update(group="swarm", kind="recorded-algorithm-comparison", execution="live",
                    task={"title": "Verified solutions from live algorithm attempts"}, reports=reports,
                    source_runs=sorted(set(runs)), candidates=candidates)
    require(evidence["decision"]["status"] == "verified", "Recorded candidates failed independent acceptance")
    ReportStore(store.root / "verification").save_evaluation(evidence, {"artifact": {
        "source_runs": evidence["source_runs"], "accepted_candidates": accepted, "solutions": artifacts,
    }})
    return evidence
