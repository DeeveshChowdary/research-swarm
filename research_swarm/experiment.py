"""A repeatable coding trial with a different pinned model for each solution."""

import json

from .model import canonical, require

PROBLEM = (
    "Implement encode(values) in each assigned Python file. Return a list of (value, count) tuples "
    "for consecutive equal integers, in input order. Return [] for empty input. Use the standard library."
)
CHECK = """\
from itertools import product
from itertools import groupby
from runpy import run_path
import sys

encode = run_path(sys.argv[1])["encode"]
cases = 0
for size in range(8):
    for sample in product(range(-1, 2), repeat=size):
        result = encode(list(sample))
        expected = [(value, len(list(group))) for value, group in groupby(sample)]
        assert result == expected
        cases += 1
print(f"{cases} run-length cases passed")
"""
ORACLE = """\
def encode(values):
    counts = []
    for value in values:
        if counts and counts[-1][0] == value:
            previous, count = counts[-1]
            counts[-1] = (previous, count + 1)
        else:
            counts.append((value, 1))
    return counts
"""


def spec(workers: list[dict]) -> dict:
    unique = []
    seen = set()
    for worker in workers:
        if worker["model"] not in seen:
            unique.append(worker["id"])
            seen.add(worker["model"])
    require(len(unique) >= 3, "The trial requires three ready, distinct model IDs with the coding capability")
    slots = [[name] for name in unique[:3]]
    for index, spare in enumerate(unique[3:27]):
        slots[index % 3].append(spare)
    outputs = [f"candidate_{index + 1}.py" for index in range(3)]
    return {
        "objective": PROBLEM, "outputs": outputs,
        "inputs": {"trial-slots.json": canonical({name: slot for name, slot in zip(outputs, slots)})},
        "verification_inputs": {"check_candidates.py": CHECK, "run_length_oracle.py": ORACLE},
        "checks": [
            {"id": f"candidate-{index + 1}", "kind": "test", "argv": ["python", "check_candidates.py", name],
             "stdout": "3280 run-length cases passed\n"}
            for index, name in enumerate(outputs)
        ],
        "scientific_checks": [
            {"id": f"scientific-{index + 1}", "kind": "code", "output": name, "function": "encode",
             "oracle": "run_length_oracle.py",
             "arguments": [{"kind": "integer_list", "min": -20, "max": 20, "max_length": 24}],
             "exhaustive": {"min": -1, "max": 1, "max_length": 7}}
            for index, name in enumerate(outputs)
        ],
    }


def is_trial(brief: dict) -> bool:
    return brief["objective"] == PROBLEM and "trial-slots.json" in brief["inputs"]


def plan(brief: dict) -> dict:
    slots = json.loads(brief["inputs"]["trial-slots.json"])
    return {"tasks": [
        {"id": name.removesuffix(".py").replace("_", "-"), "instruction": PROBLEM, "outputs": [name],
         "depends_on": [], "capability": "coding", "max_attempts": len(candidates) + 1,
         "worker_candidates": candidates}
        for name, candidates in sorted(slots.items())
    ]}


def check_plan(brief: dict, proposal: dict) -> dict:
    if not is_trial(brief):
        return proposal
    slots = json.loads(brief["inputs"]["trial-slots.json"])
    for task in proposal["tasks"]:
        require(
            len(task["outputs"]) == 1 and task.get("executor", "worker") == "worker" and not task["depends_on"]
            and task.get("worker_candidates") == slots[task["outputs"][0]] and task["capability"] == "coding",
            "Trial candidates must execute independently on the exact ordered model slots",
        )
    return proposal
