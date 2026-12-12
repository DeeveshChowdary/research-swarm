"""The supervisor: an explicit, auditable acceptance procedure over recorded evidence.

There is no voting. A model's opinion is data that is stored next to the decision; it is never an input
to the status. The rules below are evaluated in order and every one of them is reported with the
evidence that met or failed it, so a decision can be re-derived from the stored reports alone.

    R1  Any report that is `rejected` makes the decision `rejected`.
    R2  Required contracts must all be present (`required_contracts`).
    R3  Every report must itself be `verified` (an inconclusive report is never rounded up).
    R4  Evidence quality must reach `min_evidence_tier` for every report.
    R5  Empirical and scientific contracts need at least `recomputed` assurance (or `tested`
        for re-executed experiments); a model approval can never stand in for it.
    R6  Isolation must be at least `required_isolation` wherever untrusted code ran.
    R7  An unanswered model objection downgrades `verified` to `inconclusive`. Objections can never
        cause rejection: only deterministic evidence can.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from ..model import digest
from .contracts import (ASSURANCE_NONE, FINDINGS, INCONCLUSIVE, REJECTED, VERIFIED)

ASSURANCE_ORDER = ["none", "consistent", "tested", "recomputed", "exhaustive", "proved"]
TIER_ORDER = ["none", "weak", "moderate", "strong"]
EMPIRICAL_CONTRACTS = {
    "statistical_validity", "benchmark_integrity", "experimental_reproducibility", "claim_evidence",
    "reference_integrity", "novelty_prior_art",
}
# Minimum assurance by contract family. Empirical results must be recomputed from data, not just consistent.
MIN_ASSURANCE = {
    "code_correctness": "tested", "mathematical_correctness": "tested", "statistical_validity": "recomputed",
    "benchmark_integrity": "recomputed", "experimental_reproducibility": "tested", "claim_evidence": "consistent",
    "reference_integrity": "recomputed", "novelty_prior_art": "proved",
}


@dataclass
class ModelOpinion:
    """A model's assessment. Recorded and compared with the deterministic result; never counted."""

    model: str
    verdict: str            # "approve" | "reject" | "abstain"
    rationale: str = ""
    role: str = "supervisor"
    subject: str = ""

    def to_dict(self) -> dict:
        return dict(self.__dict__)


@dataclass
class AcceptancePolicy:
    required_contracts: tuple[str, ...] = ()
    min_evidence_tier: str = "moderate"
    required_isolation: str = "restricted"   # "restricted" or "container"
    max_revision_rounds: int = 3
    objections_block: bool = True
    independence: str = "model"              # "model" or "provider"

    def to_dict(self) -> dict:
        return {
            "required_contracts": list(self.required_contracts), "min_evidence_tier": self.min_evidence_tier,
            "required_isolation": self.required_isolation, "max_revision_rounds": self.max_revision_rounds,
            "objections_block": self.objections_block, "independence": self.independence,
            "never_counts": ["model approval", "model majority", "self-reported confidence"],
        }


@dataclass
class Criterion:
    rule: str
    description: str
    met: bool
    detail: str = ""
    evidence: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return dict(self.__dict__)


def _at_least(order: list[str], value: str, floor: str) -> bool:
    return order.index(value) >= order.index(floor) if value in order and floor in order else False


class Supervisor:
    def __init__(self, policy: AcceptancePolicy | None = None) -> None:
        self.policy = policy or AcceptancePolicy()

    def decide(self, subject: str, reports: list[dict], opinions: list[ModelOpinion] = (), *, history: list[dict] | None = None,
               extra_findings: list[dict] = ()) -> dict:
        policy = self.policy
        criteria: list[Criterion] = []
        reasons: list[str] = []
        history = history or []
        ids = [f"{r['contract']}:{r['sha256'][:12]}" for r in reports]

        rejected = [r for r in reports if r["status"] == REJECTED]
        blocking_extra = [f for f in extra_findings if f.get("severity") == "blocking"]
        criteria.append(Criterion("R1", "No deterministic validator rejected the work", not rejected and not blocking_extra,
                                  "; ".join([f"{r['contract']} rejected: " + ", ".join(sorted({f['code'] for f in r['findings']
                                                                                         if f['severity'] == 'blocking'}) or ["failed tests"])
                                             for r in rejected] + [f["code"] for f in blocking_extra]),
                                  [ids[i] for i, r in enumerate(reports) if r in rejected]))
        present = {r["contract"] for r in reports}
        missing = [c for c in policy.required_contracts if c not in present]
        criteria.append(Criterion("R2", "Every required contract produced a report", not missing, ", ".join(missing)))
        not_verified = [r for r in reports if r["status"] != VERIFIED]
        criteria.append(Criterion("R3", "Every report is verified", not not_verified and bool(reports),
                                  ", ".join(f"{r['contract']}={r['status']}" for r in not_verified) or ("no reports" if not reports else ""),
                                  [ids[i] for i, r in enumerate(reports) if r in not_verified]))
        low_quality = [r for r in reports if not _at_least(TIER_ORDER, r["evidence_quality"]["tier"], policy.min_evidence_tier)]
        criteria.append(Criterion("R4", f"Evidence quality is at least {policy.min_evidence_tier}", not low_quality,
                                  ", ".join(f"{r['contract']}={r['evidence_quality']['tier']}" for r in low_quality)))
        weak_assurance = [r for r in reports if r["status"] == VERIFIED
                          and not _at_least(ASSURANCE_ORDER, r["assurance"], MIN_ASSURANCE.get(r["contract"], "tested"))]
        criteria.append(Criterion("R5", "Assurance reaches the contract's minimum, independent of any model approval", not weak_assurance,
                                  ", ".join(f"{r['contract']}={r['assurance']} < {MIN_ASSURANCE.get(r['contract'], 'tested')}"
                                            for r in weak_assurance)))
        weak_isolation = [r for r in reports if r.get("sandbox") and policy.required_isolation == "container"
                          and r["sandbox"].get("isolation") != "container"]
        criteria.append(Criterion("R6", f"Untrusted code ran with at least {policy.required_isolation} isolation", not weak_isolation,
                                  ", ".join(r["contract"] for r in weak_isolation)))
        objections = [o for o in opinions if o.verdict == "reject"]
        unanswered = objections if policy.objections_block else []
        criteria.append(Criterion("R7", "No unanswered model objection", not unanswered,
                                  "; ".join(f"{o.model}: {o.rationale[:100]}" for o in unanswered)))

        by_rule = {c.rule: c for c in criteria}
        if not by_rule["R1"].met:
            status = REJECTED
            reasons.append("A deterministic validator rejected the work: " + by_rule["R1"].detail)
        elif all(c.met for c in criteria):
            status = VERIFIED
            reasons.append("Every acceptance criterion was met by recorded deterministic evidence.")
        else:
            status = INCONCLUSIVE
            reasons.extend(f"{c.rule}: {c.description} - {c.detail}".rstrip(" -") for c in criteria if not c.met)

        disagreements = []
        for opinion in opinions:
            if opinion.verdict == "approve" and status != VERIFIED:
                disagreements.append({
                    "type": "model_approves_but_not_verified", "model": opinion.model, "role": opinion.role,
                    "decision": status, "resolution": "The deterministic result stands; the approval is recorded and ignored.",
                    "rationale": opinion.rationale[:300],
                })
            elif opinion.verdict == "reject" and status == VERIFIED:
                disagreements.append({
                    "type": "model_rejects_but_verified", "model": opinion.model, "role": opinion.role, "decision": status,
                    "resolution": "Needs a deterministic check or human review.", "rationale": opinion.rationale[:300],
                })
            elif opinion.verdict == "reject" and status == INCONCLUSIVE:
                disagreements.append({
                    "type": "model_objection_open", "model": opinion.model, "role": opinion.role, "decision": status,
                    "resolution": "Unresolved.", "rationale": opinion.rationale[:300],
                })
        verdicts = {o.verdict for o in opinions if o.verdict != "abstain"}
        if len(verdicts) > 1:
            disagreements.append({"type": "models_disagree", "models": sorted({o.model for o in opinions}),
                                  "decision": status, "resolution": "Model disagreement is recorded; it has no effect on the status."})

        findings = [dict(f, contract=r["contract"]) for r in reports for f in r["findings"]] + list(extra_findings)
        unresolved = [f for f in findings if f["severity"] == "unresolved"]
        if objections and policy.objections_block and status == INCONCLUSIVE:
            findings.append({"code": "supervisor.model_objection", "severity": FINDINGS["supervisor.model_objection"][0],
                             "verifiability": FINDINGS["supervisor.model_objection"][1],
                             "message": "; ".join(f"{o.model}: {o.rationale[:100]}" for o in objections), "subject": subject,
                             "details": {}, "contract": "supervisor"})
        tiers = [r["evidence_quality"]["tier"] for r in reports] or ["none"]
        decision = {
            "schema": "research-swarm.decision/v1", "subject": subject, "status": status, "reasons": reasons,
            "criteria": [c.to_dict() for c in criteria], "policy": policy.to_dict(), "reports": ids,
            "disagreements": disagreements, "opinions": [o.to_dict() for o in opinions],
            "unresolved": [{"code": f["code"], "message": f["message"], "verifiability": f["verifiability"],
                            "contract": f.get("contract")} for f in unresolved],
            "evidence_quality": min(tiers, key=TIER_ORDER.index), "revision_rounds": len(history),
            "assurance": _weakest([r["assurance"] for r in reports]) if status == VERIFIED else ASSURANCE_NONE,
        }
        decision["sha256"] = digest(decision)
        return decision


def _weakest(values: list[str]) -> str:
    return min(values, key=ASSURANCE_ORDER.index) if values else ASSURANCE_NONE
