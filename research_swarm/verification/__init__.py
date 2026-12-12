"""Correctness and scientific verification.

Entry points:

* `verify_artifact(artifact, sandbox=None)`: route a JSON artifact to its contract by `artifact["kind"]`.
* `CodeVerifier.verify(spec, candidate, ...)`: code correctness for Python callables (specs hold callables,
  so they are built in Python rather than JSON).
* `VerificationWorkflow`: propose -> challenge -> test -> revise -> retest -> decide, with `Supervisor`.
* `ReportStore`: machine-readable reports, replay bundles and the index the dashboard reads.

Every contract returns the same report shape (see `contracts.ResultBuilder.build`). Status is derived from
findings and tests only; `verified` is never produced from a model's opinion.
"""

from __future__ import annotations

from .benchmark_check import verify_benchmark_artifact
from .claims import verify_claims
from .code_check import Challenge, CodeSpec, CodeVerifier, Implementation, Property, Relation
from .contracts import (BLOCKING, INCONCLUSIVE, INFO, REJECTED, UNRESOLVED, VERIFIED, FINDINGS, Finding, ResultBuilder)
from .generators import Args, Ints, ListOf, Pair, Text
from .math_check import verify_math
from .references import verify_novelty, verify_references
from .sandbox import Sandbox
from .stats_check import check_statistics
from .store import ReportStore
from .supervisor import AcceptancePolicy, ModelOpinion, Supervisor
from .workflow import (GatewayClient, ModelChallenger, ModelWorker, Proposal, Run, ScriptedClient, Task, VerificationWorkflow,
                       evaluate_artifact, evaluate_reports)

ARTIFACT_KINDS = {
    "derivation": "math", "identity": "math", "induction": "math", "universal_claim": "math",
    "statistical_claim": "stats", "dataset_split": "benchmark", "benchmark_claim": "benchmark", "reproduction": "benchmark",
    "claim_bundle": "claims", "references": "references", "novelty": "novelty",
}


def verify_artifact(artifact: dict, sandbox: Sandbox | None = None) -> dict:
    """Route a JSON artifact to the matching deterministic contract."""
    kind = artifact.get("kind")
    family = ARTIFACT_KINDS.get(kind)
    if family == "math":
        return verify_math(artifact, sandbox)
    if family == "stats":
        return check_statistics(artifact)
    if family == "benchmark":
        return verify_benchmark_artifact(artifact, sandbox)
    if family == "claims":
        return verify_claims(artifact)
    if family == "references":
        return verify_references(artifact)
    if family == "novelty":
        return verify_novelty(artifact)
    builder = ResultBuilder("unsupported", str(artifact.get("id", kind)))
    builder.add("claim.requires_human_judgment", f"No deterministic contract exists for artifact kind {kind!r}")
    return builder.build()
