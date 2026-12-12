"""Deterministic verification of model-written bounded algorithms and tests."""

import json
import random
from itertools import product

from ..algorithm_trial import PROBLEMS
from ..model import SwarmError, digest, object_fields, require
from .algorithm_language import execute, parse
from .contracts import ASSURANCE_EXHAUSTIVE, ResultBuilder


def expected(problem, xs):
    """Independent oracle enumerates slices instead of relying on a candidate's recurrence."""
    if problem == "increasing":
        def pair(a, b):
            return a < b
    else:
        def pair(a, b):
            return a % 2 != b % 2
    return max((end - start for start in range(len(xs)) for end in range(start + 1, len(xs) + 1)
                if all(pair(a, b) for a, b in zip(xs[start:end], xs[start + 1:end]))), default=0)


def valid_input(xs):
    return type(xs) is list and len(xs) <= 32 and all(type(value) is int and -100 <= value <= 100 for value in xs)


def assess(problem, subject, content):
    require(problem in PROBLEMS, "Unknown bounded algorithm")
    report = ResultBuilder("code_correctness", subject)
    report.sandbox = {"isolation": "restricted", "execution": "bounded algorithm interpreter", "network": "unavailable"}
    report.quality = {"deterministic_validators": True, "hash_pinned_inputs": True,
                      "adversarial_coverage": True, "isolated_execution": True}
    try:
        value = json.loads(content)
        object_fields(value, {"source", "tests", "counterexample"}, set(), "algorithm evidence")
        program = parse(value["source"])
        tests = value["tests"]
        require(isinstance(tests, list) and 3 <= len(tests) <= 12, "Provide three to twelve model-generated tests")
        for test in tests:
            object_fields(test, {"input", "expected"}, set(), "generated test")
            require(valid_input(test["input"]) and type(test["expected"]) is int, "Invalid model-generated test")
        require(len({digest(test["input"]) for test in tests}) == len(tests), "Generated tests must use different inputs")
        require(valid_input(value["counterexample"]), "Invalid counterexample input")
    except (SwarmError, ValueError, TypeError, RecursionError) as exc:
        report.add("code.build_error", str(exc))
        return report.build()

    source_digest = digest(value["source"])
    for index, test in enumerate(tests):
        oracle = expected(problem, test["input"])
        correct = test["expected"] == oracle
        report.test(f"generated-{index + 1}", "model_test", correct,
                    input=test["input"], expected=oracle, observed=test["expected"])
        if not correct:
            report.add("code.example_failed", f"Generated test {index + 1} has a wrong expected value")
            report.counterexample("code.example_failed", test["input"], oracle, test["expected"],
                                  "The expected value in the generated test disagrees with the slice oracle", "worker")
    witness = value["counterexample"]
    oracle = expected(problem, witness)
    report.test("witness", "model_counterexample", oracle != len(set(witness)),
                input=witness, expected=oracle, observed=len(set(witness)))
    if oracle != len(set(witness)):
        report.counterexample("code.oracle_mismatch", witness, oracle, len(set(witness)),
                              "The submitted input refutes the distinct-count heuristic", "worker")
    else:
        report.add("code.example_failed", f"The proposed counterexample gives {oracle} under both algorithms. "
                   "Choose three different numbers with no valid adjacent pair.")

    boundary = [list(xs) for size in range(7) for xs in product((-1, 0, 1), repeat=size)]
    rng = random.Random(19)
    seeded = [[rng.randint(-100, 100) for _ in range(rng.randint(0, 32))] for _ in range(48)]
    candidates = boundary + seeded + [test["input"] for test in tests] + [witness]
    repeats = True
    executed = 0
    for index, xs in enumerate(candidates):
        value = expected(problem, xs)
        try:
            first = execute(program, list(xs))
            second = execute(program, list(xs))
        except SwarmError as exc:
            report.add("code.crash", str(exc), input=xs)
            break
        repeat = first == second
        repeats &= repeat
        executed += 1
        report.test(f"oracle-{index}", "exhaustive" if index < len(boundary) else "adversarial",
                    first == value and repeat, input=xs, expected=value, observed=first)
        if first != value:
            report.add("code.oracle_mismatch", "Candidate disagrees with the independent slice oracle")
            report.counterexample("code.oracle_mismatch", xs, value, first,
                                  "Candidate disagrees with the independent slice oracle", "deterministic")
            break
        if not repeat:
            report.add("code.nondeterministic", "Candidate differed across fresh executions", input=xs)
            break
    report.assurance = ASSURANCE_EXHAUSTIVE
    finished = executed == len(candidates)
    report.reproducibility = {"status": "matched" if finished and repeats else "mismatch" if not repeats else "incomplete",
                              "runs": 2 if finished else 0}
    report.quality["independently_reproduced"] = finished and repeats
    report.metrics = {"exhaustive_inputs": min(executed, len(boundary)),
                      "seeded_inputs": max(0, min(len(seeded), executed - len(boundary))),
                      "model_tests": len(tests), "source_sha256": source_digest}
    report.notes.append("Exhaustive over lengths 0–6 and values −1, 0, 1. Larger inputs are tested, with seed 19.")
    return report.build()
