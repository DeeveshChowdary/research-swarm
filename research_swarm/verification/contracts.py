"""Verification vocabulary: statuses, assurance levels, findings and result records.

The central rule of this subsystem is structural: a status is *derived* from recorded findings and
test results by `ResultBuilder.build`. Nothing here accepts a model's opinion as an input to that
derivation. Model opinions are stored separately as advisory data (see `supervisor.py`).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from ..model import canonical, digest

VERIFIED = "verified"
REJECTED = "rejected"
INCONCLUSIVE = "inconclusive"
STATUSES = (VERIFIED, REJECTED, INCONCLUSIVE)

# Who or what can settle a claim.
MACHINE = "machine_verifiable"
EXTERNAL = "external_evidence"
HUMAN = "human_judgment"
VERIFIABILITY = (MACHINE, EXTERNAL, HUMAN)

# What a `verified` status is actually worth. The label never overstates the method used.
ASSURANCE_NONE = "none"
ASSURANCE_TESTED = "tested"          # no counterexample within a bounded, seeded search
ASSURANCE_EXHAUSTIVE = "exhaustive"  # every input of a stated finite domain was checked
ASSURANCE_RECOMPUTED = "recomputed"  # derived again from supplied raw data
ASSURANCE_PROVED = "proved"          # a deterministic proof checker accepted every step
ASSURANCE_CONSISTENT = "consistent"  # internally consistent with hash-pinned supplied evidence only
ASSURANCES = (ASSURANCE_NONE, ASSURANCE_CONSISTENT, ASSURANCE_TESTED, ASSURANCE_RECOMPUTED,
              ASSURANCE_EXHAUSTIVE, ASSURANCE_PROVED)

BLOCKING = "blocking"      # evidence contradicts the claim or violates a mandatory rule: reject
UNRESOLVED = "unresolved"  # the claim cannot be settled with the evidence supplied: inconclusive
INFO = "info"              # recorded for audit, never changes the status

# code -> (default severity, who can settle it, one-line description). Codes are the stable,
# machine-readable vocabulary used by acceptance policies, the dashboard and the benchmark scorer.
FINDINGS: dict[str, tuple[str, str, str]] = {
    # code correctness
    "code.example_failed": (BLOCKING, MACHINE, "A published example produced a different output."),
    "code.property_violated": (BLOCKING, MACHINE, "A required property failed on a generated input."),
    "code.oracle_mismatch": (BLOCKING, MACHINE, "Output differs from the trusted reference implementation."),
    "code.differential_mismatch": (BLOCKING, MACHINE, "Output differs from a reference confirmed by properties."),
    "code.unresolved_divergence": (UNRESOLVED, MACHINE, "Implementations disagree and no check decides which is wrong."),
    "code.reference_defective": (BLOCKING, MACHINE, "The reference implementation violates a required property."),
    "code.crash": (BLOCKING, MACHINE, "The implementation raised an exception on a valid input."),
    "code.timeout": (BLOCKING, MACHINE, "The implementation exceeded its per-case time budget."),
    "code.mutated_input": (BLOCKING, MACHINE, "The implementation modified its input."),
    "code.nondeterministic": (BLOCKING, MACHINE, "Repeated runs in fresh sandboxes returned different results."),
    "code.sandbox_violation": (BLOCKING, MACHINE, "The code attempted a forbidden operation (network, process, file)."),
    "code.no_decision_procedure": (UNRESOLVED, MACHINE, "No oracle or property is available to judge correctness."),
    "code.insufficient_coverage": (UNRESOLVED, MACHINE, "Fewer cases ran than the policy requires."),
    "code.weak_test_suite": (UNRESOLVED, MACHINE, "The test suite failed its own mutation audit."),
    "code.build_error": (BLOCKING, MACHINE, "The candidate could not be loaded or has no entry point."),
    "code.spec_error": (UNRESOLVED, MACHINE, "The verification specification itself is faulty."),
    # mathematics
    "math.parse_error": (BLOCKING, MACHINE, "An expression could not be parsed."),
    "math.step_invalid": (BLOCKING, MACHINE, "A derivation step does not follow from the previous one."),
    "math.cancels_zero": (BLOCKING, MACHINE, "A step divides by a quantity that the hypotheses force to zero."),
    "math.unproven_side_condition": (UNRESOLVED, MACHINE, "A step needs a non-zero side condition that is not established."),
    "math.missing_base_case": (BLOCKING, MACHINE, "An induction proof has no base case."),
    "math.base_case_invalid": (BLOCKING, MACHINE, "The induction base case is false."),
    "math.induction_step_invalid": (BLOCKING, MACHINE, "The induction step is not a valid implication."),
    "math.counterexample": (BLOCKING, MACHINE, "A concrete counterexample refutes the universal claim."),
    "math.finite_evidence_only": (UNRESOLVED, MACHINE, "Only finitely many cases were checked, which cannot establish a universal claim."),
    "math.conclusion_mismatch": (BLOCKING, MACHINE, "The derivation does not establish the stated conclusion."),
    "math.unsupported_rule": (BLOCKING, MACHINE, "A step cites an unknown inference rule."),
    # statistics
    "stats.missing_uncertainty": (UNRESOLVED, MACHINE, "An empirical claim lacks a confidence interval, standard error or sample size."),
    "stats.small_sample": (UNRESOLVED, MACHINE, "Sample size is below the minimum for the claimed inference."),
    "stats.underpowered": (UNRESOLVED, MACHINE, "Statistical power is too low to support the conclusion."),
    "stats.summary_mismatch": (BLOCKING, MACHINE, "Reported summary statistics disagree with the raw data."),
    "stats.p_value_mismatch": (BLOCKING, MACHINE, "The reported p-value disagrees with its recomputation."),
    "stats.ci_contradicts_claim": (BLOCKING, MACHINE, "The reported interval contradicts the stated conclusion."),
    "stats.not_significant": (BLOCKING, MACHINE, "Recomputed evidence does not reach the claimed significance."),
    "stats.multiple_comparisons": (BLOCKING, MACHINE, "Significance disappears after correcting for the number of tests."),
    "stats.absence_of_evidence": (BLOCKING, MACHINE, "A null result from an underpowered test is reported as proof of no effect."),
    "stats.pseudoreplication": (BLOCKING, MACHINE, "Dependent measurements are counted as independent samples."),
    # benchmark integrity and reproducibility
    "bench.exact_duplicate_leak": (BLOCKING, MACHINE, "Identical records appear in training and evaluation data."),
    "bench.near_duplicate_leak": (BLOCKING, MACHINE, "Near-identical records appear in training and evaluation data."),
    "bench.group_leak": (BLOCKING, MACHINE, "The same entity or group appears on both sides of the split."),
    "bench.temporal_leak": (BLOCKING, MACHINE, "Evaluation data precedes training data in time."),
    "bench.fit_on_eval": (BLOCKING, MACHINE, "A preprocessing or selection step was fitted on evaluation data."),
    "bench.label_leak": (BLOCKING, MACHINE, "A feature determines the label almost perfectly."),
    "bench.dataset_hash_mismatch": (BLOCKING, MACHINE, "A dataset's content hash differs from the manifest."),
    "bench.missing_provenance": (UNRESOLVED, MACHINE, "Measurement provenance (command, environment, hashes) is incomplete."),
    "bench.config_mismatch": (BLOCKING, MACHINE, "Compared systems ran under different workloads or settings."),
    "bench.statistic_mismatch": (BLOCKING, MACHINE, "Compared systems are summarised with different statistics."),
    "bench.speedup_mismatch": (BLOCKING, MACHINE, "The claimed improvement differs from the recomputed value."),
    "bench.insufficient_runs": (UNRESOLVED, MACHINE, "Too few repeated measurements to estimate variation."),
    "bench.variance_ignored": (BLOCKING, MACHINE, "The improvement is not distinguishable from run-to-run variation."),
    "bench.excludes_overhead": (BLOCKING, MACHINE, "The claim omits costs that the baseline includes."),
    "bench.unseeded": (UNRESOLVED, MACHINE, "A stochastic benchmark declares no random seed."),
    "repro.output_differs": (BLOCKING, MACHINE, "Independent re-execution produced different output."),
    "repro.claim_mismatch": (BLOCKING, MACHINE, "Re-execution does not reproduce the reported result."),
    "repro.crash": (BLOCKING, MACHINE, "The experiment failed when re-executed."),
    "repro.sandbox_violation": (BLOCKING, MACHINE, "The experiment needs network, processes or undeclared files."),
    "repro.timing_sensitive": (UNRESOLVED, MACHINE, "A deterministic result is required but only timing-dependent output exists."),
    # claims and evidence
    "claim.no_evidence": (UNRESOLVED, MACHINE, "The claim cites no evidence."),
    "claim.missing_artifact": (BLOCKING, MACHINE, "Cited evidence is not present in the evidence bundle."),
    "claim.hash_mismatch": (BLOCKING, MACHINE, "Cited evidence differs from its recorded hash."),
    "claim.value_mismatch": (BLOCKING, MACHINE, "A number asserted by the claim differs from the cited evidence."),
    "claim.contradiction": (BLOCKING, MACHINE, "Two claims cannot both be true."),
    "claim.cycle": (BLOCKING, MACHINE, "Claims form a circular ordering or circular support chain."),
    "claim.undeclared_assumption": (UNRESOLVED, MACHINE, "A claim depends on a premise nobody declared."),
    "claim.model_only_support": (UNRESOLVED, MACHINE, "The only support is a model's own assessment."),
    "claim.requires_external_evidence": (UNRESOLVED, EXTERNAL, "Settling this claim needs evidence from outside the bundle."),
    "claim.requires_human_judgment": (UNRESOLVED, HUMAN, "Settling this claim needs expert human judgment."),
    "claim.missing_uncertainty": (UNRESOLVED, MACHINE, "An empirical claim is stated without an uncertainty estimate."),
    "claim.unsupported_dependency": (BLOCKING, MACHINE, "A claim depends on a claim that was rejected."),
    # references and novelty
    "ref.invalid_identifier": (BLOCKING, MACHINE, "A DOI or arXiv identifier is malformed or impossible."),
    "ref.future_date": (BLOCKING, MACHINE, "A reference is dated after the verification reference date."),
    "ref.unresolved": (UNRESOLVED, EXTERNAL, "A reference is not in the supplied corpus; existence is unverified."),
    "ref.metadata_mismatch": (BLOCKING, MACHINE, "Cited title, authors or year contradict the corpus record."),
    "ref.quote_not_found": (BLOCKING, MACHINE, "A quotation does not appear in the cited source text."),
    "ref.duplicate_identifier": (BLOCKING, MACHINE, "One identifier is attached to conflicting bibliographic data."),
    "novelty.prior_art_overlap": (BLOCKING, MACHINE, "Earlier work in the corpus substantially overlaps the claimed contribution."),
    "novelty.priority_unverifiable": (UNRESOLVED, HUMAN, "A priority or novelty claim cannot be established by a closed corpus."),
    "novelty.search_incomplete": (UNRESOLVED, EXTERNAL, "The prior-art search does not document its coverage."),
    # supervisor and workflow
    "supervisor.model_objection": (UNRESOLVED, HUMAN, "A model raised an objection that no deterministic check resolved."),
    "workflow.independence_violation": (BLOCKING, MACHINE, "The challenger is not independent from the proposing worker."),
    "workflow.revision_budget_exhausted": (BLOCKING, MACHINE, "The worker did not fix the failure within the revision budget."),
    "sandbox.weak_isolation": (UNRESOLVED, MACHINE, "Untrusted code ran without the isolation level the policy requires."),
}


@dataclass
class Finding:
    code: str
    message: str
    severity: str | None = None
    subject: str | None = None
    details: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        default = FINDINGS.get(self.code)
        if default is None:
            raise ValueError(f"Unknown finding code: {self.code}")
        if self.severity is None:
            self.severity = default[0]

    @property
    def verifiability(self) -> str:
        return FINDINGS[self.code][1]

    def to_dict(self) -> dict:
        return {
            "code": self.code, "severity": self.severity, "verifiability": self.verifiability,
            "message": self.message, "subject": self.subject, "details": self.details,
        }


@dataclass
class TestRecord:
    """One executed check. `kind` groups them for the dashboard."""

    __test__ = False
    id: str
    kind: str
    passed: bool
    input: Any = None
    expected: Any = None
    observed: Any = None
    note: str | None = None

    def to_dict(self) -> dict:
        return {key: value for key, value in self.__dict__.items() if value is not None or key in ("passed",)}


@dataclass
class Counterexample:
    id: str
    code: str
    input: Any
    expected: Any
    observed: Any
    description: str
    origin: str  # generator or challenger that produced the input
    shrunk: bool = False

    def to_dict(self) -> dict:
        return dict(self.__dict__)


class ResultBuilder:
    """Collect tests and findings for one contract; derive status and evidence quality."""

    def __init__(self, contract: str, subject: str) -> None:
        self.contract = contract
        self.subject = subject
        self.findings: list[Finding] = []
        self.tests: list[TestRecord] = []
        self.counterexamples: list[Counterexample] = []
        self.claims: list[dict] = []
        self.assurance = ASSURANCE_NONE
        self.reproducibility: dict[str, Any] = {"status": "not_assessed", "runs": 0}
        self.metrics: dict[str, Any] = {}
        self.quality: dict[str, bool] = {}
        self.notes: list[str] = []
        self.sandbox: dict[str, Any] | None = None

    def add(self, code: str, message: str, *, severity: str | None = None, subject: str | None = None, **details) -> Finding:
        finding = Finding(code, message, severity, subject, details)
        self.findings.append(finding)
        return finding

    def test(self, id: str, kind: str, passed: bool, **fields) -> TestRecord:
        record = TestRecord(id, kind, passed, **fields)
        self.tests.append(record)
        return record

    def counterexample(self, code: str, input, expected, observed, description: str, origin: str, shrunk: bool = False) -> Counterexample:
        item = Counterexample(f"cx-{len(self.counterexamples) + 1}", code, input, expected, observed, description, origin, shrunk)
        self.counterexamples.append(item)
        return item

    def build(self) -> dict:
        blocking = [f for f in self.findings if f.severity == BLOCKING]
        unresolved = [f for f in self.findings if f.severity == UNRESOLVED]
        failed = [t for t in self.tests if not t.passed]
        if blocking or failed:
            status = REJECTED
        elif unresolved or self.assurance == ASSURANCE_NONE or not self.tests:
            status = INCONCLUSIVE
        else:
            status = VERIFIED
        if status != VERIFIED:
            assurance = ASSURANCE_NONE
        else:
            assurance = self.assurance
        by_kind: dict[str, dict[str, int]] = {}
        for record in self.tests:
            bucket = by_kind.setdefault(record.kind, {"passed": 0, "failed": 0})
            bucket["passed" if record.passed else "failed"] += 1
        result = {
            "contract": self.contract, "subject": self.subject, "status": status, "assurance": assurance,
            "findings": [f.to_dict() for f in self.findings],
            "tests": {
                "passed": len(self.tests) - len(failed), "failed": len(failed), "total": len(self.tests),
                "by_kind": dict(sorted(by_kind.items())),
                # Passing records can be numerous. The full executable record lives in the case bundle.
                "failures": [t.to_dict() for t in failed[:50]],
            },
            "counterexamples": [c.to_dict() for c in self.counterexamples],
            "claims": self.claims,
            "reproducibility": self.reproducibility,
            "metrics": self.metrics,
            "evidence_quality": evidence_quality(self.quality, status),
            "sandbox": self.sandbox,
            "notes": self.notes,
        }
        result["sha256"] = digest(result)
        return result


# Components of evidence quality. Each is a yes/no fact about how the result was obtained.
QUALITY_COMPONENTS = {
    "deterministic_validators": "Every verdict was computed by deterministic code, not a model.",
    "hash_pinned_inputs": "Inputs and artifacts are pinned by content hash.",
    "independently_reproduced": "The result was recomputed in a fresh environment with the same outcome.",
    "adversarial_coverage": "Adversarially generated or challenger-supplied inputs were executed.",
    "uncertainty_quantified": "Empirical quantities carry intervals, sample sizes or variance.",
    "raw_data_available": "Conclusions were recomputed from raw data rather than trusted summaries.",
    "isolated_execution": "Untrusted code ran in a credential-free, network-blocked sandbox.",
}


def evidence_quality(flags: dict[str, bool], status: str) -> dict:
    """Rule-based tiers: strong needs every applicable component; none of this reads model output."""
    applicable = {name: bool(flags[name]) for name in QUALITY_COMPONENTS if name in flags}
    met = sorted(name for name, value in applicable.items() if value)
    missing = sorted(name for name, value in applicable.items() if not value)
    if not applicable or "deterministic_validators" in missing:
        tier = "none"
    elif not missing:
        tier = "strong"
    elif len(met) >= max(2, (len(applicable) + 1) // 2):
        tier = "moderate"
    else:
        tier = "weak"
    return {"tier": tier, "met": met, "missing": missing}


def stable(value: Any) -> Any:
    """Round-trip through canonical JSON so reports compare and hash identically."""
    import json

    return json.loads(canonical(value))
