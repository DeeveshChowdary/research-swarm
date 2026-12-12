"""Propose -> challenge -> test -> revise -> retest -> decide.

Roles and what each is allowed to influence:

* `Worker` proposes an implementation (or other artifact). It sees the task statement, the published
  examples and, on later rounds, the minimal counterexamples that broke its previous attempt.
* `Challenger` is a different model. It sees the task and the proposal and returns *inputs*. Those inputs
  are data and are executed by the trusted verifier; a challenger never supplies an expected answer or
  code that judges the candidate, so it cannot approve or fail anything on its own authority.
* The deterministic verifier (`CodeVerifier` and the other contracts) produces the evidence.
* The `Supervisor` applies the acceptance policy to that evidence. Model opinions are stored beside
  the decision and never counted.

The model integration seam is `ModelClient`. Codex's gateway (`research_swarm.gateways.Gateway.chat`) can
be wrapped by `GatewayClient` without changes; tests and the demo use `ScriptedClient`.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any, Callable, Protocol

from ..model import SwarmError, digest
from .code_check import Challenge, CodeSpec, CodeVerifier, Implementation
from .contracts import INCONCLUSIVE, REJECTED, VERIFIED, FINDINGS
from .supervisor import AcceptancePolicy, ModelOpinion, Supervisor

MAX_CHALLENGES = 60
MAX_CHALLENGE_BYTES = 20_000


# ---- model seam --------------------------------------------------------------------------------------

class ModelClient(Protocol):
    """Anything that can answer a prompt as a specific, attributable model."""

    identity: dict   # {"provider": ..., "model": ...}; the same shape Codex's gateway uses for workers

    def complete(self, system: str, prompt: str) -> str: ...


class ScriptedClient:
    """Deterministic stand-in for a model: replays canned responses, recording every prompt it receives."""

    def __init__(self, identity: dict, responses: list[str | Callable[[str, str], str]]) -> None:
        self.identity = identity
        self.responses = list(responses)
        self.calls: list[dict] = []

    def complete(self, system: str, prompt: str) -> str:
        self.calls.append({"system": system, "prompt": prompt})
        if not self.responses:
            raise SwarmError(f"{self.identity} has no scripted response left")
        item = self.responses.pop(0) if len(self.responses) > 1 else self.responses[0]
        return item(system, prompt) if callable(item) else item


class GatewayClient:
    """Adapter for `research_swarm.gateways.Gateway.chat(worker, body, audit)`.

    `worker` is the same pinned worker object the orchestrator already uses (provider, model, route, ...),
    so strict pinning, free-only enforcement and provenance auditing stay in the gateway.
    """

    def __init__(self, gateway, worker: dict, audit: Callable[[dict], None] = lambda details: None, temperature: float = 0.0) -> None:
        self.gateway, self.worker, self.audit, self.temperature = gateway, worker, audit, temperature
        self.identity = {"provider": worker["provider"], "model": worker["model"]}

    def complete(self, system: str, prompt: str) -> str:
        body = {"messages": [{"role": "system", "content": system}, {"role": "user", "content": prompt}],
                "temperature": self.temperature, "max_tokens": 1400}
        result = self.gateway.chat(self.worker, body, self.audit)
        return result["choices"][0]["message"]["content"]


def extract_json(text: str) -> Any:
    text = text.strip()
    fenced = re.search(r"```(?:json)?\s*\n(.*?)\n```", text, re.S)
    if fenced:
        text = fenced.group(1)
    try:
        return json.loads(text)
    except ValueError as exc:
        raise SwarmError("Model did not return valid JSON") from exc


# ---- roles -------------------------------------------------------------------------------------------

@dataclass
class Task:
    id: str
    title: str
    statement: str
    spec: CodeSpec
    references: list[Implementation] = field(default_factory=list)


@dataclass
class Proposal:
    implementation: Implementation
    notes: str = ""


class Worker(Protocol):
    identity: dict

    def propose(self, task: Task, feedback: dict | None) -> Proposal: ...


class Challenger(Protocol):
    identity: dict

    def challenge(self, task: Task, proposal: Proposal, history: list[dict]) -> list[Challenge]: ...


class ModelWorker:
    SYSTEM = ("You write a single Python module. Reply with one JSON object: "
              '{"files": {"solution.py": "<source>"}, "notes": "<short>"}. Standard library only.')

    def __init__(self, client: ModelClient) -> None:
        self.client, self.identity = client, client.identity

    def propose(self, task: Task, feedback: dict | None) -> Proposal:
        prompt = {"task": task.statement, "function": task.spec.function,
                  "examples": [{"args": a, "expected": e} for a, e in task.spec.examples], "feedback": feedback}
        value = extract_json(self.client.complete(self.SYSTEM, json.dumps(prompt)))
        files = value.get("files")
        if not isinstance(files, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in files.items()):
            raise SwarmError("Worker returned no files")
        impl = Implementation(f"{self.identity['model']}", files, function=task.spec.function, author=json.dumps(self.identity))
        return Proposal(impl, str(value.get("notes", ""))[:500])


class ModelChallenger:
    SYSTEM = ("You try to break another model's code. Reply with one JSON object: "
              '{"cases": [{"args": [<positional arguments>], "rationale": "<why this may fail>"}]}. '
              "Provide inputs only. Do not provide expected outputs.")

    def __init__(self, client: ModelClient) -> None:
        self.client, self.identity = client, client.identity

    def challenge(self, task: Task, proposal: Proposal, history: list[dict]) -> list[Challenge]:
        prompt = {"task": task.statement, "function": task.spec.function, "source": proposal.implementation.files,
                  "arguments": task.spec.inputs.describe(),
                  "already_tried": [h.get("input") for h in history][-20:]}
        value = extract_json(self.client.complete(self.SYSTEM, json.dumps(prompt)))
        return clean_challenges(value.get("cases", []), json.dumps(self.identity))


def clean_challenges(items: Any, source: str) -> list[Challenge]:
    """Challengers are untrusted too: bound count and size, and keep only well-formed argument lists."""
    out = []
    for item in items if isinstance(items, list) else []:
        if not isinstance(item, dict) or not isinstance(item.get("args"), list):
            continue
        try:
            encoded = json.dumps(item["args"], allow_nan=False)
        except (TypeError, ValueError):
            continue
        if len(encoded) > MAX_CHALLENGE_BYTES:
            continue
        out.append(Challenge(item["args"], source, str(item.get("rationale", ""))[:300]))
        if len(out) >= MAX_CHALLENGES:
            break
    return out


# ---- the loop ----------------------------------------------------------------------------------------

def independent(worker: dict, challenger: dict, level: str = "model") -> bool:
    if level == "provider":
        return worker.get("provider") != challenger.get("provider")
    return (worker.get("provider"), worker.get("model")) != (challenger.get("provider"), challenger.get("model"))


def feedback_from(report: dict) -> dict:
    """What the worker may learn from a failed round: minimal counterexamples and finding codes, nothing else."""
    return {
        "status": report["status"],
        "findings": [{"code": f["code"], "message": f["message"]} for f in report["findings"] if f["severity"] != "info"][:10],
        "counterexamples": [{"input": c["input"], "expected": c["expected"], "observed": c["observed"], "why": c["description"]}
                            for c in report["counterexamples"][:5]],
    }


@dataclass
class Run:
    id: str
    task: Task
    rounds: list[dict]
    decision: dict
    final_report: dict
    final_bundle: dict | None
    worker: dict
    challenger: dict
    policy: AcceptancePolicy

    def to_dict(self) -> dict:
        final = self.final_report
        counterexamples = [dict(c, round=r["round"]) for r in self.rounds for c in r["report"]["counterexamples"]]
        record = {
            "schema": "research-swarm.verification-run/v1", "id": self.id,
            "task": {"id": self.task.id, "title": self.task.title, "statement": self.task.statement, "contract": "code_correctness"},
            "participants": {"worker": self.worker, "challenger": self.challenger,
                             "independent": independent(self.worker, self.challenger, self.policy.independence),
                             "independence_level": self.policy.independence},
            "rounds": self.rounds, "decision": self.decision, "final_report": final,
            "summary": summarize(self.decision, [final], counterexamples),
        }
        record["sha256"] = digest(record)
        return record


def summarize(decision: dict, reports: list[dict], counterexamples: list[dict] | None = None) -> dict:
    """The flat view the dashboard and CLI render."""
    unresolved_claims = [c for r in reports for c in r.get("claims", []) if c.get("status") != VERIFIED]
    return {
        "status": decision["status"], "assurance": decision["assurance"],
        "tests_passed": sum(r["tests"]["passed"] for r in reports), "tests_failed": sum(r["tests"]["failed"] for r in reports),
        "counterexamples": len(counterexamples if counterexamples is not None else [c for r in reports for c in r["counterexamples"]]),
        "evidence_quality": decision["evidence_quality"],
        "reproducibility": sorted({r["reproducibility"].get("status", "not_assessed") for r in reports}),
        "unresolved": decision["unresolved"], "unresolved_claims": unresolved_claims,
        "disagreements": decision["disagreements"], "revision_rounds": decision["revision_rounds"],
        "contracts": sorted({r["contract"] for r in reports}),
    }


class VerificationWorkflow:
    def __init__(self, verifier: CodeVerifier | None = None, policy: AcceptancePolicy | None = None) -> None:
        self.verifier = verifier or CodeVerifier()
        self.policy = policy or AcceptancePolicy(required_contracts=("code_correctness",))
        self.supervisor = Supervisor(self.policy)

    def run(
        self, task: Task, worker: Worker, challenger: Challenger, *,
        reviewers: list[Callable[[Task, Proposal, dict], ModelOpinion]] = (), run_id: str | None = None,
    ) -> Run:
        run_id = run_id or f"{task.id}-{digest([task.id, worker.identity, challenger.identity])[:10]}"
        if not independent(worker.identity, challenger.identity, self.policy.independence):
            finding = {"code": "workflow.independence_violation", "severity": FINDINGS["workflow.independence_violation"][0],
                       "verifiability": FINDINGS["workflow.independence_violation"][1],
                       "message": f"Worker and challenger are both {worker.identity}", "subject": task.id, "details": {}}
            decision = self.supervisor.decide(task.id, [], [], extra_findings=[finding])
            empty = {"contract": "code_correctness", "subject": task.id, "status": REJECTED, "assurance": "none", "findings": [finding],
                     "tests": {"passed": 0, "failed": 0, "total": 0, "by_kind": {}, "failures": []}, "counterexamples": [], "claims": [],
                     "reproducibility": {"status": "not_assessed"}, "metrics": {}, "notes": [], "sandbox": None,
                     "evidence_quality": {"tier": "none", "met": [], "missing": []}, "sha256": digest(finding)}
            return Run(run_id, task, [], decision, empty, None, worker.identity, challenger.identity, self.policy)

        rounds: list[dict] = []
        challenges: list[Challenge] = []
        regression: list[list] = []
        history: list[dict] = []
        feedback: dict | None = None
        report = bundle = proposal = None
        for round_number in range(self.policy.max_revision_rounds + 1):
            proposal = worker.propose(task, feedback)
            new = challenger.challenge(task, proposal, history)
            seen = {digest(c.args) for c in challenges}
            challenges += [c for c in new if digest(c.args) not in seen]
            report, bundle = self.verifier.verify(
                task.spec, proposal.implementation, references=task.references, challenges=challenges, regression=regression,
                round_number=round_number,
            )
            opinions = [review(task, proposal, report) for review in reviewers]
            rounds.append({
                "round": round_number,
                "proposal": {"worker": worker.identity, "implementation_sha256": proposal.implementation.sha256,
                             "files": proposal.implementation.files, "notes": proposal.notes},
                "challenges": [{"args": c.args, "source": c.source, "rationale": c.rationale} for c in challenges],
                "report": report, "opinions": [o.to_dict() for o in opinions], "feedback_sent": None,
            })
            for cx in report["counterexamples"]:
                regression.append(cx["input"] if isinstance(cx["input"], list) else [cx["input"]])
                history.append({"input": cx["input"], "round": round_number})
            if report["status"] != REJECTED:
                break
            feedback = feedback_from(report)
            rounds[-1]["feedback_sent"] = feedback
        extra = []
        if report["status"] == REJECTED:
            extra.append({"code": "workflow.revision_budget_exhausted", "severity": FINDINGS["workflow.revision_budget_exhausted"][0],
                          "verifiability": FINDINGS["workflow.revision_budget_exhausted"][1],
                          "message": f"Still rejected after {len(rounds)} attempt(s)", "subject": task.id, "details": {}})
        decision = self.supervisor.decide(task.id, [report], [ModelOpinion(**o) for r in rounds[-1:] for o in r["opinions"]],
                                          history=rounds[:-1], extra_findings=extra if report["status"] == REJECTED else [])
        return Run(run_id, task, rounds, decision, report, bundle, worker.identity, challenger.identity, self.policy)


def evaluate_reports(subject: str, reports: list[dict], policy: AcceptancePolicy | None = None,
                     opinions: list[ModelOpinion] = (), *, history: list[dict] | None = None) -> dict:
    """Decision for artifacts that need no revision loop (statistics, benchmarks, claims, references)."""
    decision = Supervisor(policy or AcceptancePolicy()).decide(subject, reports, list(opinions), history=history)
    return {"schema": "research-swarm.verification-run/v1", "id": subject, "decision": decision, "reports": reports,
            "summary": summarize(decision, reports)}


def evaluate_artifact(artifact: dict, sandbox=None, policy: AcceptancePolicy | None = None, opinions: list[ModelOpinion] = (),
                      title: str | None = None) -> dict:
    """Verify one JSON artifact with its contract and return a stored-run record (report, decision, summary)."""
    from . import verify_artifact  # deferred: the package __init__ imports this module
    report = verify_artifact(artifact, sandbox)
    subject = str(artifact.get("id") or artifact.get("kind", "artifact"))
    record = evaluate_reports(subject, [report], policy, opinions)
    record["kind"] = artifact.get("kind", "unknown")
    record["task"] = {"id": subject, "title": title or subject, "contract": report["contract"], "artifact_kind": artifact.get("kind")}
    return record
