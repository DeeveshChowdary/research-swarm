"""Claim-graph contract: evidence binding, contradictions, cycles, hidden assumptions, model-only support.

Bundle shape:

    {"id", "artifacts": {name: {"data": ..., "sha256": optional}},
     "results": {name: <report from another contract, only `status` and `sha256` are read>},
     "assumptions": [{"id", "text", "checked_by": optional result name}],
     "claims": [{"id", "text", "kind": "empirical" | "mathematical" | "code" | "definition" | "interpretation" | "novelty",
                 "evidence": [{"artifact": name, "sha256": h} | {"result": name} | {"type": "model_opinion", ...}],
                 "asserts": {"subject", "quantity", "op", "value", "path": optional, "tolerance": optional},
                 "uncertainty": optional, "depends_on": [ids], "requires": [assumption ids],
                 "requires_external": bool, "requires_human": bool, "model_assessments": [...]}],
     "orderings": [[faster_id, slower_id], ...]}

A claim is verified only when every piece of non-model evidence it cites was either produced by a
deterministic contract and verified, or is a hashed artifact whose asserted value was recomputed here.
Model assessments are recorded and ignored for the status.
"""

from __future__ import annotations

from ..model import digest
from .contracts import (ASSURANCE_CONSISTENT, BLOCKING, INCONCLUSIVE, REJECTED, UNRESOLVED, VERIFIED, ResultBuilder)

OPERATORS = {
    "==": lambda a, b, tol: abs(a - b) <= tol if isinstance(a, (int, float)) and isinstance(b, (int, float)) else a == b,
    "<": lambda a, b, tol: a < b, "<=": lambda a, b, tol: a <= b + tol,
    ">": lambda a, b, tol: a > b, ">=": lambda a, b, tol: a >= b - tol,
}
SELF_EVIDENT_KINDS = {"definition"}


def _resolve(data, path: str):
    node = data
    for part in path.split("."):
        node = node[int(part)] if isinstance(node, list) else node[part]
    return node


def _interval(assertion: dict):
    """Closed/open interval the assertion allows for its quantity, as (lo, lo_open, hi, hi_open)."""
    op, value = assertion["op"], assertion["value"]
    inf = float("inf")
    if op == "==":
        return value, False, value, False
    if op == "<":
        return -inf, True, value, True
    if op == "<=":
        return -inf, True, value, False
    if op == ">":
        return value, True, inf, True
    return value, False, inf, True


def _disjoint(a: dict, b: dict) -> bool:
    if not all(isinstance(x["value"], (int, float)) for x in (a, b)):
        return a["op"] == "==" and b["op"] == "==" and a["value"] != b["value"]
    lo1, lo1o, hi1, hi1o = _interval(a)
    lo2, lo2o, hi2, hi2o = _interval(b)
    lo, hi = max(lo1, lo2), min(hi1, hi2)
    lo_open = (lo1 == lo and lo1o) or (lo2 == lo and lo2o)
    hi_open = (hi1 == hi and hi1o) or (hi2 == hi and hi2o)
    return lo > hi or (lo == hi and (lo_open or hi_open))


def _find_cycle(graph: dict[str, list[str]]) -> list[str] | None:
    state: dict[str, int] = {}
    stack: list[str] = []

    def visit(node: str):
        state[node] = 1
        stack.append(node)
        for nxt in graph.get(node, ()):
            if state.get(nxt) == 1:
                return stack[stack.index(nxt):] + [nxt]
            if nxt not in state:
                found = visit(nxt)
                if found:
                    return found
        stack.pop()
        state[node] = 2
        return None

    for node in list(graph):
        if node not in state:
            found = visit(node)
            if found:
                return found
    return None


def verify_claims(bundle: dict) -> dict:
    builder = ResultBuilder("claim_evidence", bundle.get("id", "claims"))
    builder.quality = {"deterministic_validators": True, "hash_pinned_inputs": True, "raw_data_available": True}
    builder.reproducibility = {"status": "deterministic", "runs": 1, "note": "Graph and value checks over the evidence bundle."}
    claims = {c["id"]: c for c in bundle.get("claims", [])}
    artifacts, results = bundle.get("artifacts", {}), bundle.get("results", {})
    assumptions = {a["id"]: a for a in bundle.get("assumptions", [])}
    builder.metrics = {"claims": len(claims), "artifacts": len(artifacts), "results": len(results)}

    for cid, claim in claims.items():
        kind = claim.get("kind", "empirical")
        evidence = claim.get("evidence", [])
        grounded = []   # evidence that can legitimately support a status
        for item in evidence:
            if item.get("type") == "model_opinion":
                continue
            if "artifact" in item:
                name = item["artifact"]
                if name not in artifacts:
                    builder.add("claim.missing_artifact", f"Claim {cid} cites artifact {name!r}, which is not in the bundle", subject=cid)
                    builder.test(f"{cid}:artifact:{name}", "evidence_binding", False)
                    continue
                actual = digest(artifacts[name].get("data"))
                expected = item.get("sha256") or artifacts[name].get("sha256")
                if expected and expected != actual:
                    builder.add("claim.hash_mismatch", f"Claim {cid}: artifact {name!r} hashes to {actual[:12]} but {expected[:12]} was recorded",
                                subject=cid)
                    builder.test(f"{cid}:hash:{name}", "evidence_binding", False, expected=expected, observed=actual)
                    continue
                builder.test(f"{cid}:hash:{name}", "evidence_binding", True)
                grounded.append(("artifact", name))
            elif "result" in item:
                name = item["result"]
                if name not in results:
                    builder.add("claim.missing_artifact", f"Claim {cid} cites result {name!r}, which is not in the bundle", subject=cid)
                    builder.test(f"{cid}:result:{name}", "evidence_binding", False)
                    continue
                grounded.append(("result", name))

        assertion = claim.get("asserts")
        if assertion:
            _check_assertion(builder, cid, assertion, claim, artifacts)

        has_model = bool(claim.get("model_assessments")) or any(i.get("type") == "model_opinion" for i in evidence)
        if not grounded and kind not in SELF_EVIDENT_KINDS and not claim.get("depends_on"):
            if has_model:
                builder.add("claim.model_only_support", f"Claim {cid} is supported only by model assessments, which cannot establish it",
                            subject=cid)
            else:
                builder.add("claim.no_evidence", f"Claim {cid} cites no evidence", subject=cid)
        if kind == "empirical" and assertion and isinstance(assertion.get("value"), (int, float)) and not claim.get("uncertainty"):
            builder.add("claim.missing_uncertainty", f"Empirical claim {cid} states a number without an uncertainty estimate", subject=cid)
        if claim.get("requires_external"):
            builder.add("claim.requires_external_evidence", f"Claim {cid} needs evidence from outside the bundle", subject=cid)
        if claim.get("requires_human") or kind in ("interpretation", "novelty"):
            builder.add("claim.requires_human_judgment", f"Claim {cid} ({kind}) needs expert judgment; no deterministic check settles it",
                        subject=cid)
        for dep in claim.get("depends_on", []):
            if dep not in claims:
                builder.add("claim.undeclared_assumption", f"Claim {cid} depends on unknown claim {dep}", subject=cid)
        for req in claim.get("requires", []):
            if req not in assumptions:
                builder.add("claim.undeclared_assumption", f"Claim {cid} relies on assumption {req!r}, which is never declared",
                            subject=cid)
            else:
                checked = assumptions[req].get("checked_by")
                state = results.get(checked, {}).get("status") if checked else None
                if state == VERIFIED:
                    builder.test(f"{cid}:assumption:{req}", "assumptions", True)
                elif state == REJECTED:
                    builder.test(f"{cid}:assumption:{req}", "assumptions", False, note="the check of this assumption was rejected")
                    builder.add("claim.undeclared_assumption", f"Assumption {req!r} used by claim {cid} failed its check", subject=cid,
                                severity=BLOCKING)
                else:
                    builder.add("claim.requires_human_judgment", f"Assumption {req!r} used by claim {cid} was accepted without a "
                                "verified check", subject=cid)

    # Contradictions between assertions on the same quantity.
    by_quantity: dict[tuple, list[tuple[str, dict]]] = {}
    for cid, claim in claims.items():
        a = claim.get("asserts")
        if a and "subject" in a and "quantity" in a:
            by_quantity.setdefault((a["subject"], a["quantity"]), []).append((cid, a))
    for (subject, quantity), group in by_quantity.items():
        for i in range(len(group)):
            for j in range(i + 1, len(group)):
                (c1, a1), (c2, a2) = group[i], group[j]
                if _disjoint(a1, a2):
                    builder.add("claim.contradiction", f"Claims {c1} and {c2} cannot both hold: {subject}.{quantity} "
                                f"{a1['op']} {a1['value']} versus {a2['op']} {a2['value']}", subject=c1, other=c2)
                    builder.counterexample("claim.contradiction", {"claims": [c1, c2], "quantity": f"{subject}.{quantity}"},
                                           "jointly satisfiable", [f"{a1['op']} {a1['value']}", f"{a2['op']} {a2['value']}"],
                                           "Empty intersection", "interval_check")
    builder.test("no_contradictions", "consistency", not any(f.code == "claim.contradiction" for f in builder.findings))
    for cid, claim in claims.items():
        for other in claim.get("negates", []):
            if other in claims:
                builder.add("claim.contradiction", f"Claim {cid} explicitly negates {other}, and both are asserted", subject=cid, other=other)

    # Circular support and circular orderings.
    support_graph = {cid: [d for d in c.get("depends_on", []) if d in claims] for cid, c in claims.items()}
    cycle = _find_cycle(support_graph)
    builder.test("acyclic_support", "consistency", cycle is None, observed=cycle)
    if cycle:
        builder.add("claim.cycle", "Circular support: " + " -> ".join(cycle), subject=cycle[0], cycle=cycle)
        builder.counterexample("claim.cycle", {"claims": cycle[:-1]}, "acyclic dependency graph", cycle, "Claims justify each other", "graph_check")
    order_graph: dict[str, list[str]] = {}
    for faster, slower in bundle.get("orderings", []):
        order_graph.setdefault(faster, []).append(slower)
        order_graph.setdefault(slower, [])
    order_cycle = _find_cycle(order_graph)
    builder.test("acyclic_ordering", "consistency", order_cycle is None, observed=order_cycle)
    if order_cycle:
        builder.add("claim.cycle", "Circular ordering: " + " > ".join(order_cycle), cycle=order_cycle)
        builder.counterexample("claim.cycle", {"ordering": order_cycle[:-1]}, "a strict order", order_cycle,
                               "Ordering claims form a cycle, so they cannot all be true", "graph_check")

    # Per-claim status, propagated through dependencies.
    statuses: dict[str, str] = {}
    cyclic = set(cycle or [])

    def status_of(cid: str, trail: tuple = ()) -> str:
        if cid in statuses:
            return statuses[cid]
        if cid in cyclic:
            statuses[cid] = REJECTED
            return REJECTED
        if cid in trail:
            return REJECTED
        claim = claims[cid]
        own = [f for f in builder.findings if f.subject == cid or f.details.get("other") == cid]
        status = VERIFIED
        if any(f.severity == BLOCKING for f in own):
            status = REJECTED
        elif any(f.severity == UNRESOLVED for f in own):
            status = INCONCLUSIVE
        else:
            for item in claim.get("evidence", []):
                if "result" in item:
                    state = results.get(item["result"], {}).get("status")
                    if state == REJECTED:
                        builder.add("claim.unsupported_dependency",
                                    f"Claim {cid} rests on verification result {item['result']!r}, which was rejected", subject=cid)
                        status = REJECTED
                        break
                    if state != VERIFIED:
                        status = INCONCLUSIVE
        for dep in claim.get("depends_on", []):
            if dep not in claims:
                continue
            dep_status = status_of(dep, trail + (cid,))
            if dep_status == REJECTED:
                builder.add("claim.unsupported_dependency", f"Claim {cid} depends on rejected claim {dep}", subject=cid)
                status = REJECTED
            elif dep_status != VERIFIED and status == VERIFIED:
                status = INCONCLUSIVE
        grounded_any = any(("artifact" in i or "result" in i) for i in claim.get("evidence", [])) or claim.get("depends_on") \
            or claim.get("kind") in SELF_EVIDENT_KINDS
        if status == VERIFIED and not grounded_any:
            status = INCONCLUSIVE
        statuses[cid] = status
        return status

    for cid in claims:
        status_of(cid)
    for cid, claim in claims.items():
        builder.claims.append({
            "id": cid, "text": claim.get("text", ""), "kind": claim.get("kind", "empirical"), "status": statuses[cid],
            "reasons": sorted({f.code for f in builder.findings if f.subject == cid}),
            "verifiability": sorted({f.verifiability for f in builder.findings if f.subject == cid}) or ["machine_verifiable"],
            "model_assessments": claim.get("model_assessments", []),
        })
    builder.metrics.update({
        "verified_claims": sum(1 for s in statuses.values() if s == VERIFIED),
        "rejected_claims": sum(1 for s in statuses.values() if s == REJECTED),
        "unresolved_claims": sum(1 for s in statuses.values() if s == INCONCLUSIVE),
    })
    builder.assurance = ASSURANCE_CONSISTENT
    if any(s != VERIFIED for s in statuses.values()) and not any(f.severity in (BLOCKING, UNRESOLVED) for f in builder.findings):
        builder.add("claim.no_evidence", "Some claims are not backed by any verified evidence", severity=UNRESOLVED)
    return builder.build()


def _check_assertion(builder: ResultBuilder, cid: str, assertion: dict, claim: dict, artifacts: dict) -> None:
    """If the assertion names a path into an artifact, compare the asserted number with the artifact's value."""
    path = assertion.get("path")
    if not path:
        return
    name = next((i["artifact"] for i in claim.get("evidence", []) if "artifact" in i and i["artifact"] in artifacts), None)
    if name is None:
        return
    try:
        actual = _resolve(artifacts[name]["data"], path)
    except (KeyError, IndexError, TypeError, ValueError):
        builder.add("claim.value_mismatch", f"Claim {cid}: path {path!r} does not exist in artifact {name!r}", subject=cid)
        builder.test(f"{cid}:value", "evidence_binding", False, note="missing path")
        return
    tolerance = float(assertion.get("tolerance", 0.0))
    ok = OPERATORS[assertion["op"]](actual, assertion["value"], tolerance)
    builder.test(f"{cid}:value", "evidence_binding", ok, expected=assertion["value"], observed=actual)
    if not ok:
        builder.add("claim.value_mismatch", f"Claim {cid} asserts {path} {assertion['op']} {assertion['value']} but {name!r} has {actual}",
                    subject=cid, asserted=assertion["value"], actual=actual)
        builder.counterexample("claim.value_mismatch", {"claim": cid, "path": path}, assertion["value"], actual,
                               "Asserted value differs from the cited artifact", "evidence_lookup")
