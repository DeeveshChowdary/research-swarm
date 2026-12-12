"""Workspace contracts for objectives submitted through the dashboard."""

from .model import Unavailable, require

OUTPUTS = ["research.md", "evaluation.md", "summary.md"]
EXAMPLE = "Compare retrieval strategies for a small, frequently updated document collection."
CONTRACT = """Write three Markdown files in UTF-8:
- research.md starts with "# Research" and explains the approach, observations and any evidence.
- evaluation.md starts with "# Evaluation" and gives acceptance criteria, limitations and uncertainty.
- summary.md starts with "# Summary", includes the exact text of objective.txt, and refers to
  research.md and evaluation.md by filename. Summarize findings and next steps.
Distinguish hypotheses from evidence and identify unavailable data or untested claims.
"""
CHECK_SCRIPT = """import sys
from pathlib import Path

objective = Path("objective.txt").read_text(encoding="utf-8").rstrip("\\n")
headings = {"research.md": "# Research", "evaluation.md": "# Evaluation", "summary.md": "# Summary"}
documents = {name: Path(name).read_text(encoding="utf-8") for name in headings}
check = sys.argv[1]
if check == "structure":
    for name, heading in headings.items():
        lines = documents[name].splitlines()
        assert lines[0] == heading and any(line.strip() for line in lines[1:]), name
    print("3 deliverables match the document contract.")
elif check == "objective":
    assert objective and objective in documents["summary.md"]
    print("The summary preserves the submitted objective.")
elif check == "references":
    for name in ("research.md", "evaluation.md"):
        assert name in documents["summary.md"], name
    print("The summary references both supporting artifacts.")
else:
    raise ValueError(check)
"""
CHECKS = [
    {"id": "structure", "kind": "test", "argv": ["python", "check_deliverables.py", "structure"],
     "stdout": "3 deliverables match the document contract.\n"},
    {"id": "objective", "kind": "test", "argv": ["python", "check_deliverables.py", "objective"],
     "stdout": "The summary preserves the submitted objective.\n"},
    {"id": "references", "kind": "reproducibility", "argv": ["python", "check_deliverables.py", "references"],
     "stdout": "The summary references both supporting artifacts.\n"},
]
TASKS = [
    {"id": "research", "instruction": "Sketch the research approach and required evidence.",
     "capability": "research", "depends_on": [], "outputs": ["research.md"]},
    {"id": "evaluation", "instruction": "Write evaluation criteria and limitations.",
     "capability": "evaluation", "depends_on": [], "outputs": ["evaluation.md"]},
    {"id": "summary", "instruction": "Synthesize the supporting documents.",
     "capability": "writing", "depends_on": ["research", "evaluation"], "outputs": ["summary.md"]},
]
WORKERS = [
    {"id": "mock-quota", "capabilities": ["research"], "priority": 10, "cooldown_seconds": 0},
    {"id": "mock-research", "capabilities": ["research"]},
    {"id": "mock-evaluation", "capabilities": ["evaluation"]},
    {"id": "mock-writer", "capabilities": ["writing"]},
]


def spec(objective: str) -> dict:
    return {
        "objective": objective,
        "inputs": {"objective.txt": objective + "\n", "deliverables.txt": CONTRACT},
        "outputs": OUTPUTS,
        "verification_inputs": {"check_deliverables.py": CHECK_SCRIPT},
        "checks": CHECKS,
    }


def matches(brief: dict) -> bool:
    return brief["outputs"] == OUTPUTS and brief["inputs"] == spec(brief["objective"])["inputs"]


def plan(label: str) -> dict:
    if label == "codex":
        return {"tasks": [{**task, "max_attempts": 2} for task in TASKS]}
    return {"tasks": TASKS}


def review(stage: str, value: dict, *, hosted=False) -> dict:
    if stage == "plan":
        approved = {task["id"] for task in TASKS} == {task["id"] for task in value["tasks"]}
        reason = "The scripted plan assigns all three deliverables."
    else:
        approved = value["verification"]["passed"] and set(value["files"]) == set(OUTPUTS)
        reason = ("The hosted worker documents passed the objective and deliverable checks." if hosted else
                  "The generated demo documents passed the objective and deliverable checks.")
    return {"approve": approved, "reason": reason if approved else "The objective contract was unmet."}


def mock_outputs(objective: str) -> dict[str, str]:
    return {
        "research.md": (
            "# Research\n\n**Demo worksheet.** Mock agents generated this research approach.\n\n"
            "## Objective\n\n" + objective + "\n\n"
            "## Approach\n\n"
            "- Identify the decision this research should support.\n"
            "- Gather representative evidence and record where each item came from.\n"
            "- Compare candidate explanations against the same criteria.\n"
        ),
        "evaluation.md": (
            "# Evaluation\n\n**Demo worksheet.** The checklist has no observed data.\n\n"
            "## Acceptance criteria\n\n"
            "- Describe the minimum evidence needed to answer the objective.\n"
            "- Record assumptions, failure cases, and criteria for rejecting a hypothesis.\n"
            "- Retain the evidence and configuration needed to repeat the evaluation.\n"
        ),
        "summary.md": (
            "# Summary\n\n**Demo result.** Mock agents built a research worksheet for this objective.\n\n"
            "## Submitted objective\n\n" + objective + "\n\n"
            "## Supporting documents\n\n"
            "- `research.md` outlines the approach.\n"
            "- `evaluation.md` lists acceptance criteria and limits.\n\n"
            "Verification checked document structure, objective preservation, and artifact references.\n"
        ),
    }


def implement(label: str, task: dict, objective: str, inputs: dict) -> dict[str, str]:
    if label == "mock-quota":
        raise Unavailable("Simulated provider quota exhausted (429)")
    artifacts = mock_outputs(objective)
    if task["id"] == "summary":
        for name in ("research.md", "evaluation.md"):
            require(inputs.get(name) == artifacts[name], f"Dependency missing from workspace: {name}")
    return {name: artifacts[name] for name in task["outputs"]}
