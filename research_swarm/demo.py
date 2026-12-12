"""Offline fixture for an independently checked integer statistics task."""

from .model import SwarmError, Unavailable

MOMENTS = """\
from fractions import Fraction


def mean(values):
    if not values:
        raise ValueError("empty sample")
    return Fraction(sum(values), len(values))
"""
SPREAD = """\
from moments import mean


def variance(values):
    center = mean(values)
    return mean([(value - center) ** 2 for value in values])
"""
BENCHMARK = """\
import json
from moments import mean
from spread import variance

values = [(17 * index + 3) % 10 for index in range(10000)]
print(json.dumps({
    "samples": len(values),
    "mean_times_2": int(mean(values) * 2),
    "variance_times_4": int(variance(values) * 4),
}, sort_keys=True))
"""
TESTS = """\
from fractions import Fraction
from moments import mean
from spread import variance

assert mean([1, 2]) == Fraction(3, 2)
assert mean([-5, 5]) == 0
assert variance([1, 2]) == Fraction(1, 4)
assert variance([8]) == 0
for function in (mean, variance):
    try:
        function([])
    except ValueError:
        pass
    else:
        raise AssertionError("empty sample was accepted")
"""
ASSUMPTIONS = """\
from fractions import Fraction
from itertools import product
from moments import mean
from spread import variance

cases = 0
for size in range(1, 5):
    for sample in product(range(-2, 3), repeat=size):
        center = Fraction(sum(sample), size)
        expected = Fraction(sum(x * x for x in sample), size) - center ** 2
        assert mean(sample) == center
        assert variance(sample) == expected >= 0
        assert variance([2 * x + 7 for x in sample]) == 4 * expected
        cases += 1
print(cases)
"""
BENCHMARK_CHECK = """\
from contextlib import redirect_stdout
from fractions import Fraction
from io import StringIO
import json
import runpy
from moments import mean
from spread import variance

sample = [(17 * index + 3) % 10 for index in range(10000)]
observed_mean = mean(sample)
observed_variance = variance(sample)
assert observed_mean == Fraction(9, 2)
assert observed_variance == Fraction(33, 4)
expected = {"samples": len(sample), "mean_times_2": 9, "variance_times_4": 33}
output = StringIO()
with redirect_stdout(output):
    runpy.run_path("benchmark.py", run_name="__main__")
assert json.loads(output.getvalue()) == expected
print(json.dumps(expected, sort_keys=True))
"""
OUTPUTS = {"moments.py": MOMENTS, "spread.py": SPREAD, "benchmark.py": BENCHMARK}
SPEC = {
    "objective": (
        "Implement mean(values) in moments.py and population variance(values) in spread.py for integer samples. "
        "Return exact fractions and raise ValueError for empty samples. In benchmark.py, evaluate the sequence "
        "(17 * index + 3) % 10 for index 0 through 9999. Print a JSON object with three integer values: "
        "samples (count), mean_times_2 (twice the mean), and variance_times_4 (four times the variance)."
    ),
    "inputs": {},
    "verification_inputs": {
        "check_tests.py": TESTS, "check_math.py": ASSUMPTIONS, "check_benchmark.py": BENCHMARK_CHECK,
    },
    "outputs": list(OUTPUTS),
    "checks": [
        {"id": "syntax", "kind": "code", "argv": ["python", "-m", "py_compile", *OUTPUTS]},
        {"id": "examples", "kind": "test", "argv": ["python", "check_tests.py"]},
        {"id": "identities", "kind": "math", "argv": ["python", "check_math.py"], "stdout": "780\n"},
        {
            "id": "batch", "kind": "benchmark", "argv": ["python", "check_benchmark.py"],
            "stdout": '{"mean_times_2": 9, "samples": 10000, "variance_times_4": 33}\n',
            "metrics": {
                "samples": {"min": 10000, "max": 10000},
                "mean_times_2": {"min": 9, "max": 9},
                "variance_times_4": {"min": 33, "max": 33},
            },
        },
    ],
}
WORKERS = [
    {"id": "mock-flaky", "capabilities": ["python"], "priority": 10, "cooldown_seconds": 0},
    {"id": "mock-python", "capabilities": ["python"], "priority": 0},
    {"id": "mock-math", "capabilities": ["math"], "priority": 0},
    {"id": "mock-bench", "capabilities": ["benchmark"], "priority": 0},
    {"id": "mock-offline", "capabilities": ["python"], "priority": 20, "enabled": False},
]
PLAN = {
    "tasks": [
        {
            "id": "moments", "instruction": "Implement moments.mean(values) using fractions. Reject empty samples.",
            "capability": "python", "depends_on": [], "outputs": ["moments.py"],
        },
        {
            "id": "spread", "instruction": "Implement spread.variance(values) using moments.mean. Reject empty samples.",
            "capability": "math", "depends_on": ["moments"], "outputs": ["spread.py"],
        },
        {
            "id": "benchmark", "instruction": "Implement the objective's benchmark using moments.mean and spread.variance.",
            "capability": "benchmark", "depends_on": [], "outputs": ["benchmark.py"],
        },
    ]
}


def propose(supervisor: str) -> dict:
    tasks = PLAN["tasks"]
    if supervisor == "codex":
        tasks = [{**task, "max_attempts": 2} for task in tasks]
    return {"tasks": tasks}


def review(supervisor: str, stage: str, value: dict) -> dict:
    if stage == "plan":
        approved = {"moments", "spread", "benchmark"} == {task["id"] for task in value["tasks"]}
        reason = "The plan assigns all three deliverables and orders their dependencies."
    elif supervisor == "claude":
        approved = value["verification"]["passed"] and "spread.py" in value["files"]
        reason = "The independent checks passed and the variance implementation is present."
    else:
        checks = {check["id"]: check for check in value["verification"]["checks"]}
        approved = checks["identities"]["stdout"] == "780\n" and checks["batch"]["passed"]
        reason = "The executable identities and benchmark match their expected results."
    return {"approve": approved, "reason": reason if approved else "The fixture acceptance criteria were unmet."}


def implement(agent: str, task: dict, inputs: dict) -> dict[str, str]:
    if agent == "mock-flaky":
        raise Unavailable("Mock provider returned 429 (quota exhausted)")
    if not set(task["depends_on"]) <= {path.removesuffix(".py") for path in inputs}:
        raise SwarmError("Mock worker did not receive dependency artifacts")
    return {path: OUTPUTS[path] for path in task["outputs"]}
