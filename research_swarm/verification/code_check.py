"""Code-correctness contract: examples, properties, metamorphic relations, differential testing,
adversarial inputs, exhaustive small-scope checks and independent reproduction.

Design rules enforced here:

* Expected values come from the trusted side (examples, oracle, properties). The sandboxed candidate
  returns raw values only. A candidate cannot report that it passed.
* An unverified reference is not an oracle. A disagreement with it becomes a blocking finding only
  when a property confirms which side is wrong. Otherwise it is `code.unresolved_divergence`.
* Failures are shrunk to a minimal input and preserved as executable counterexamples.
* Every random draw derives from a stated seed, so the verification itself is reproducible.
"""

from __future__ import annotations

import copy
import hashlib
import math
import random
from dataclasses import dataclass, field
from fractions import Fraction
from typing import Any, Callable, Iterable

from ..model import digest
from .contracts import (ASSURANCE_EXHAUSTIVE, ASSURANCE_TESTED, INFO, ResultBuilder)
from .generators import Args, case_key
from .sandbox import Sandbox, decode_value, module_name


@dataclass
class Implementation:
    name: str
    files: dict[str, str]
    function: str = "solve"
    entry_file: str = "solution.py"
    author: str = ""

    @property
    def sha256(self) -> str:
        return digest({"files": self.files, "function": self.function, "entry": self.entry_file})


@dataclass
class Property:
    """`check(args, output)` returns True/None for pass, or False/str (a reason) for failure."""

    name: str
    check: Callable[[list, Any], Any]


@dataclass
class Relation:
    """Metamorphic relation: `transform(args)` yields follow-up args; `relate(out1, out2, args1, args2)`."""

    name: str
    transform: Callable[[list], list | None]
    relate: Callable[[Any, Any, list, list], Any]


@dataclass
class Challenge:
    """An input proposed by an independent challenger. It is data, never executable code."""

    args: list
    source: str
    rationale: str = ""


@dataclass
class CodeSpec:
    id: str
    inputs: Args
    function: str = "solve"
    examples: list[tuple[list, Any]] = field(default_factory=list)       # visible to the worker
    edge_cases: list[list] = field(default_factory=list)
    properties: list[Property] = field(default_factory=list)
    relations: list[Relation] = field(default_factory=list)
    oracle: Implementation | None = None
    oracle_trust: str = "trusted"  # "trusted" or "unverified"
    equal: Callable[[Any, Any], bool] | None = None
    float_tol: float = 1e-9
    random_cases: int = 200
    adversarial_cases: int = 300
    max_size: int = 24
    exhaustive: tuple[str, Callable[[], Iterable[list]]] | None = None
    allow_mutation: bool = False
    case_timeout: float = 2.0
    min_cases: int = 100
    salt: str = "v1"


def seeded(*parts: Any) -> random.Random:
    return random.Random(int(hashlib.sha256("|".join(map(str, parts)).encode()).hexdigest()[:16], 16))


def values_equal(a: Any, b: Any, tol: float = 1e-9) -> bool:
    if isinstance(a, bool) or isinstance(b, bool):
        return isinstance(a, bool) and isinstance(b, bool) and a == b
    if isinstance(a, (int, Fraction)) and isinstance(b, (int, Fraction)):
        return a == b
    if isinstance(a, (int, float, Fraction)) and isinstance(b, (int, float, Fraction)):
        x, y = float(a), float(b)
        if math.isnan(x) or math.isnan(y):
            return math.isnan(x) and math.isnan(y)
        return math.isclose(x, y, rel_tol=tol, abs_tol=tol)
    if isinstance(a, (list, tuple)) and isinstance(b, (list, tuple)):
        return len(a) == len(b) and all(values_equal(x, y, tol) for x, y in zip(a, b))
    if isinstance(a, dict) and isinstance(b, dict):
        return a.keys() == b.keys() and all(values_equal(a[k], b[k], tol) for k in a)
    return a == b


def show(value: Any) -> Any:
    """JSON-friendly rendering of a decoded value, for reports."""
    if isinstance(value, Fraction):
        return {"__fraction__": [value.numerator, value.denominator]}
    if isinstance(value, (list, tuple)):
        return [show(item) for item in value]
    if isinstance(value, (set, frozenset)):
        return {"__set__": sorted((show(item) for item in value), key=repr)}
    if isinstance(value, dict):
        return {"__dict__": [[show(k), show(v)] for k, v in sorted(value.items(), key=repr)]}
    if isinstance(value, float) and (math.isnan(value) or math.isinf(value)):
        return {"__float__": repr(value)}
    return value


def raised(result: dict) -> str | None:
    return result["error"].split(":")[0] if not result["ok"] else None


@dataclass
class Failure:
    fid: str          # stable identity used while shrinking
    code: str
    expected: Any
    observed: Any
    description: str
    severity: str | None = None
    subject: str | None = None


class CodeVerifier:
    def __init__(self, sandbox: Sandbox | None = None, *, hashseeds: tuple[str, str] = ("0", "1")) -> None:
        self.sandbox = sandbox or Sandbox()
        self.hashseeds = hashseeds

    # -- execution ------------------------------------------------------------------------------

    def _execute(self, impl: Implementation, cases: list[list], spec: CodeSpec, hashseed: str = "0") -> dict:
        """Run cases. A lost batch (hang that defeats the per-case timer) is bisected to the culprit."""
        out = self.sandbox.run_cases(
            impl.files, module_name(impl.entry_file), impl.function, cases, hashseed=hashseed,
            case_timeout=spec.case_timeout,
        )
        if out["loaded"] and len(out["results"]) == len(cases):
            return out
        if out["loaded"] or not out["error"] or len(cases) == 0:
            return out
        if out["timed_out"] and len(cases) > 1:
            middle = len(cases) // 2
            left = self._execute(impl, cases[:middle], spec, hashseed)
            right = self._execute(impl, cases[middle:], spec, hashseed)
            if left["loaded"] and right["loaded"]:
                return {**left, "results": left["results"] + right["results"],
                        "violations": sorted(set(left["violations"] + right["violations"]))}
            return left if not left["loaded"] else right
        if out["timed_out"]:
            return {**out, "loaded": True, "error": None,
                    "results": [{"ok": False, "kind": "timeout", "error": "batch timeout"}]}
        return out

    # -- judging --------------------------------------------------------------------------------

    def _decode(self, result: dict) -> Any:
        return decode_value(result["value"])

    def _equal(self, spec: CodeSpec, a: Any, b: Any) -> bool:
        return spec.equal(a, b) if spec.equal else values_equal(a, b, spec.float_tol)

    def _property_failures(self, spec: CodeSpec, args: list, value: Any, builder: ResultBuilder) -> list[Failure]:
        failures = []
        for prop in spec.properties:
            try:
                verdict = prop.check(copy.deepcopy(args), value)
            except Exception as exc:  # the specification is faulty, not the candidate
                builder.add("code.spec_error", f"Property {prop.name} raised {type(exc).__name__}: {exc}", subject=prop.name)
                continue
            if verdict is False or isinstance(verdict, str):
                failures.append(Failure(
                    f"prop:{prop.name}", "code.property_violated", f"property {prop.name} holds",
                    show(value), verdict if isinstance(verdict, str) else f"Property violated: {prop.name}",
                ))
        return failures

    def _evaluate(
        self, spec: CodeSpec, impl: Implementation, cases: list[dict], references: list[Implementation],
        builder: ResultBuilder, *, hashseed: str = "0", cache: dict | None = None,
    ) -> tuple[list[list[Failure]], dict]:
        """Run `impl` and the oracle/references on `cases`. Returns failures per case and raw outputs."""
        inputs = [case["args"] for case in cases]
        got = self._execute(impl, inputs, spec, hashseed)
        if not got["loaded"]:
            return [[Failure("build", "code.build_error", None, got["error"], f"Candidate could not run: {got['error']}")]
                    for _ in cases], {"candidate": got}
        raw: dict[str, Any] = {"candidate": got}
        judges: list[tuple[str, Implementation, str]] = []
        if spec.oracle:
            judges.append(("oracle", spec.oracle, spec.oracle_trust))
        judges.extend((f"ref:{ref.name}", ref, "unverified") for ref in references)
        judged = {}
        for label, judge, trust in judges:
            key = (label, tuple(case_key(a) for a in inputs))
            if cache is not None and key in cache:
                judged[label] = cache[key]
            else:
                judged[label] = self._execute(judge, inputs, spec, "0")
                if cache is not None:
                    cache[key] = judged[label]
            raw[label] = judged[label]
            if trust == "trusted" and (
                not judged[label]["loaded"] or judged[label]["violations"]
                or len(judged[label]["results"]) != len(inputs)
                or any(not value["ok"] and value["kind"] != "exception" for value in judged[label]["results"])
            ):
                builder.add("code.spec_error", "Trusted reference did not execute cleanly for all inputs")
        all_failures: list[list[Failure]] = []
        for index, case in enumerate(cases):
            result = got["results"][index]
            failures: list[Failure] = []
            if not result["ok"]:
                violated = result["error"].startswith("PermissionError: sandbox:")
                expected_raise = None
                for label, _judge, trust in judges:
                    if (trust == "trusted" and label == "oracle" and judged[label]["loaded"]
                            and index < len(judged[label]["results"])):
                        expected_raise = raised(judged[label]["results"][index])
                if violated:
                    failures.append(Failure("sandbox", "code.sandbox_violation", None, result["error"], result["error"]))
                elif expected_raise is not None:
                    if result["error"].split(":")[0] != expected_raise:
                        failures.append(Failure("oracle", "code.oracle_mismatch", {"raises": expected_raise},
                                                {"raises": result["error"]}, "Raised a different exception than the reference"))
                elif result["kind"] == "timeout":
                    failures.append(Failure("timeout", "code.timeout", None, result["error"], "Exceeded the per-case time budget"))
                else:
                    failures.append(Failure("crash", "code.crash", None, result["error"], f"Raised {result['error']} on a valid input"))
                all_failures.append(failures)
                continue
            value = self._decode(result)
            if result.get("mutated") and not spec.allow_mutation:
                failures.append(Failure("mutated", "code.mutated_input", "input unchanged", "input modified",
                                        "The function modified its argument"))
            expected = case.get("expected", None)
            if "expected" in case:
                if not self._equal(spec, value, expected):
                    failures.append(Failure("example", "code.example_failed", show(expected), show(value),
                                            "Output differs from the published example"))
            prop_failures = self._property_failures(spec, case["args"], value, builder)
            failures.extend(prop_failures)
            for label, _judge, trust in judges:
                ref = judged[label]
                if not ref["loaded"] or index >= len(ref["results"]):
                    continue
                other = ref["results"][index]
                if not other["ok"]:
                    if trust == "trusted":
                        failures.append(Failure(label, "code.oracle_mismatch", {"raises": other["error"]}, show(value),
                                                "Reference raised on an input where the candidate returned a value"))
                    continue
                reference_value = self._decode(other)
                if self._equal(spec, value, reference_value):
                    continue
                if trust == "trusted":
                    failures.append(Failure(label, "code.oracle_mismatch", show(reference_value), show(value),
                                            "Output differs from the trusted reference"))
                    continue
                reference_props = self._property_failures(spec, case["args"], reference_value, builder)
                if prop_failures and not reference_props:
                    failures.append(Failure(label, "code.differential_mismatch", show(reference_value), show(value),
                                            "Output differs from a reference that satisfies all properties",
                                            subject=label))
                elif reference_props and not prop_failures:
                    failures.append(Failure(label, "code.reference_defective", show(value), show(reference_value),
                                            "The reference violates a property where the candidate does not",
                                            severity=INFO, subject=label))
                else:
                    failures.append(Failure(label, "code.unresolved_divergence", show(reference_value), show(value),
                                            "Implementations disagree and no property decides which is wrong",
                                            subject=label))
            all_failures.append(failures)
        return all_failures, raw

    # -- case construction ------------------------------------------------------------------------

    def _build_cases(self, spec: CodeSpec, challenges, regression, round_number: int, strategies: set[str]) -> list[dict]:
        cases: list[dict] = []
        seen: set[str] = set()

        def add(args, origin, **extra):
            key = case_key(args)
            if key not in seen:
                seen.add(key)
                cases.append({"id": f"c{len(cases) + 1}", "origin": origin, "args": args, **extra})

        if "examples" in strategies:
            for args, expected in spec.examples:
                add(args, "example", expected=expected)
        if "edge" in strategies:
            for args in spec.edge_cases:
                add(args, "edge")
        if "regression" in strategies:
            for args in regression:
                add(args, "regression")
        if "challenge" in strategies:
            for challenge in challenges:
                add(challenge.args, f"challenge:{challenge.source}")
        if "random" in strategies:
            rng = seeded(spec.id, spec.salt, "random", round_number)
            for index in range(spec.random_cases):
                add(spec.inputs.generate(rng, 1 + index * spec.max_size // max(1, spec.random_cases)), "random")
        if "adversarial" in strategies:
            rng = seeded(spec.id, spec.salt, "adversarial", round_number)
            for _ in range(spec.adversarial_cases):
                add(spec.inputs.adversarial(rng), "adversarial")
        if "exhaustive" in strategies and spec.exhaustive:
            for args in spec.exhaustive[1]():
                add(args, "exhaustive")
        return cases

    def _with_relations(self, spec: CodeSpec, cases: list[dict]) -> list[dict]:
        if not spec.relations:
            return cases
        extended = list(cases)
        seen = {case_key(case["args"]) for case in cases}
        for case in cases:
            for relation in spec.relations:
                try:
                    follow = relation.transform(case["args"])
                except Exception:
                    follow = None
                if follow is None:
                    continue
                key = case_key(follow)
                extended.append({"id": f"{case['id']}~{relation.name}", "origin": f"meta:{relation.name}", "args": follow,
                                 "parent": case["id"], "relation": relation.name})
                seen.add(key)
        return extended

    def _relation_failures(self, spec: CodeSpec, cases: list[dict], got: dict, builder: ResultBuilder) -> dict[str, list[Failure]]:
        by_id = {case["id"]: (case, got["results"][index]) for index, case in enumerate(cases)}
        out: dict[str, list[Failure]] = {}
        relations = {r.name: r for r in spec.relations}
        for case in cases:
            if "relation" not in case:
                continue
            base, base_result = by_id[case["parent"]]
            _, follow_result = by_id[case["id"]]
            if not (base_result["ok"] and follow_result["ok"]):
                continue
            relation = relations[case["relation"]]
            first, second = decode_value(base_result["value"]), decode_value(follow_result["value"])
            try:
                verdict = relation.relate(first, second, base["args"], case["args"])
            except Exception as exc:
                builder.add("code.spec_error", f"Relation {relation.name} raised {type(exc).__name__}: {exc}", subject=relation.name)
                continue
            if verdict is False or isinstance(verdict, str):
                out.setdefault(case["id"], []).append(Failure(
                    f"meta:{relation.name}", "code.property_violated", f"relation {relation.name} holds", show(second),
                    verdict if isinstance(verdict, str) else f"Metamorphic relation violated: {relation.name}",
                ))
        return out

    # -- shrinking -------------------------------------------------------------------------------

    def _shrink(self, spec, impl, references, builder, args: list, failure: Failure, cache) -> tuple[list, int, Failure]:
        """Greedy shrink: keep the simplest neighbour that still fails with the same identity."""
        current = args
        fid = failure.fid
        steps = 0
        for _ in range(14):
            neighbours = []
            seen = {case_key(current)}
            for candidate in spec.inputs.shrink(current):
                key = case_key(candidate)
                if key not in seen:
                    seen.add(key)
                    neighbours.append(candidate)
                if len(neighbours) >= 48:
                    break
            if not neighbours:
                break
            cases = [{"id": f"s{i}", "origin": "shrink", "args": a} for i, a in enumerate(neighbours)]
            cases = self._with_relations(spec, cases) if fid.startswith("meta:") else cases
            scratch = ResultBuilder("scratch", "scratch")
            failures, raw = self._evaluate(spec, impl, cases, references, scratch, cache=cache)
            if fid.startswith("meta:"):
                relation_failures = self._relation_failures(spec, cases, raw["candidate"], scratch)
                failures = [relation_failures.get(case["id"], []) + failures[i] for i, case in enumerate(cases)]
            chosen = next(((case["args"], x) for case, f in zip(cases, failures) if "relation" not in case
                           for x in f if x.fid == fid), None)
            if chosen is None:
                break
            current, failure, steps = chosen[0], chosen[1], steps + 1
        return current, steps, failure

    # -- the contract ----------------------------------------------------------------------------

    def verify(
        self, spec: CodeSpec, candidate: Implementation, *, references: Iterable[Implementation] = (),
        challenges: Iterable[Challenge] = (), regression: Iterable[list] = (), round_number: int = 0,
        strategies: Iterable[str] = ("examples", "edge", "regression", "challenge", "random", "adversarial", "exhaustive"),
    ) -> tuple[dict, dict]:
        """Returns (contract result, case bundle). The bundle holds every executed case for replay."""
        references = list(references)
        strategies = set(strategies)
        builder = ResultBuilder("code_correctness", candidate.name)
        builder.sandbox = self.sandbox.describe()
        challenges = list(challenges)
        base = self._build_cases(spec, challenges, list(regression), round_number, strategies)
        cases = self._with_relations(spec, base)
        cache: dict = {}
        failures, raw = self._evaluate(spec, candidate, cases, references, builder, cache=cache)
        got = raw["candidate"]
        # A second run in a fresh workspace with another hash seed checks determinism and hash-order dependence.
        replicate = self._execute(candidate, [c["args"] for c in cases], spec, self.hashseeds[1]) if got["loaded"] else got
        identical = got["loaded"] and replicate["loaded"] and got["results"] == replicate["results"]
        builder.reproducibility = {
            "status": "reproduced" if identical else "not_reproduced" if got["loaded"] else "not_assessed",
            "runs": 2 if got["loaded"] else 1, "hash_seeds": list(self.hashseeds),
            "note": "Candidate outputs compared across two fresh sandboxes with different PYTHONHASHSEED values.",
        }
        if got["loaded"] and not identical:
            index = next((i for i, (a, b) in enumerate(zip(got["results"], replicate["results"])) if a != b), 0)
            first = got["results"][index]
            second = replicate["results"][index] if len(replicate["results"]) > index else replicate["error"]
            builder.add("code.nondeterministic", "Fresh sandboxes returned different results for the same inputs",
                        input=cases[index]["args"], first=first, second=second)
            builder.counterexample("code.nondeterministic", cases[index]["args"], first,
                                   second, "Same input, different result across fresh runs",
                                   cases[index]["origin"])
        violations = sorted(set(got["violations"] + replicate["violations"]))
        if violations:
            builder.add("code.sandbox_violation", "Attempted forbidden operations: " + "; ".join(violations[:5]),
                        attempts=violations)
        if not got["loaded"]:
            builder.add("code.build_error", f"Candidate could not run: {got['error']}")
        meta = self._relation_failures(spec, cases, got, builder) if got["loaded"] else {}
        first_failure: dict[str, dict] = {}
        for index, case in enumerate(cases):
            case_failures = failures[index] + meta.get(case["id"], [])
            passed = not [f for f in case_failures if f.code != "code.reference_defective"]
            kind = {"example": "example", "edge": "edge", "regression": "regression", "random": "property",
                    "adversarial": "adversarial", "exhaustive": "exhaustive"}.get(case["origin"].split(":")[0], "adversarial")
            if case["origin"].startswith("meta:"):
                kind = "metamorphic"
            if case["origin"].startswith("challenge"):
                kind = "challenge"
            if got["loaded"]:
                builder.test(f"{case['id']}", kind, passed, **({} if passed else {
                    "input": case["args"], "note": case_failures[0].description}))
            for failure in case_failures:
                first_failure.setdefault(failure.fid + "|" + failure.code, {"failure": failure, "case": case})
        # Findings and shrunk counterexamples: one per distinct failure identity.
        reported: set[str] = set()
        for key, item in sorted(first_failure.items(), key=lambda pair: pair[0]):
            failure, case = item["failure"], item["case"]
            if failure.code in ("code.build_error", "code.sandbox_violation"):
                continue
            minimal, steps = (case["args"], 0)
            if failure.fid not in ("timeout", "sandbox", "build"):
                target = case["args"] if "parent" not in case else next(c for c in cases if c["id"] == case["parent"])["args"]
                minimal, steps, failure = self._shrink(spec, candidate, references, builder, target, failure, cache)
            marker = (failure.code, failure.fid)
            if marker in reported:
                continue
            reported.add(marker)
            if failure.severity == INFO:
                builder.add(failure.code, failure.description, severity=INFO, subject=failure.subject, input=minimal)
                continue
            builder.add(failure.code, failure.description, subject=failure.subject or failure.fid,
                        input=minimal, origin=case["origin"])
            builder.counterexample(failure.code, minimal, failure.expected, failure.observed,
                                   failure.description, case["origin"], shrunk=steps > 0)
        # Decision procedure and coverage.
        if got["loaded"] and not (spec.oracle or spec.properties or spec.relations or spec.examples):
            builder.add("code.no_decision_procedure", "The specification has no oracle, property or example")
        elif got["loaded"] and not (spec.oracle or spec.properties or spec.relations):
            builder.add("code.no_decision_procedure", "Only published examples can judge the candidate: it may be hard-coded to them")
        executed = len([c for c in cases if c["origin"] != "example"])
        if got["loaded"] and executed < spec.min_cases:
            builder.add("code.insufficient_coverage", f"Only {executed} hidden cases ran; the policy requires {spec.min_cases}")
        origins: dict[str, int] = {}
        for case in cases:
            origins[case["origin"].split(":")[0]] = origins.get(case["origin"].split(":")[0], 0) + 1
        builder.metrics = {
            "cases": len(cases), "by_origin": dict(sorted(origins.items())), "seed_salt": spec.salt, "round": round_number,
            "candidate_sha256": candidate.sha256, "oracle": spec.oracle.name if spec.oracle else None,
            "oracle_trust": spec.oracle_trust if spec.oracle else None, "references": [r.name for r in references],
            "properties": [p.name for p in spec.properties], "relations": [r.name for r in spec.relations],
            "generators": spec.inputs.describe(),
        }
        exhaustive = origins.get("exhaustive", 0)
        if spec.exhaustive and exhaustive and spec.oracle and spec.oracle_trust == "trusted":
            builder.assurance = ASSURANCE_EXHAUSTIVE
            builder.notes.append(f"Exhaustive over scope: {spec.exhaustive[0]} ({exhaustive} inputs). Larger inputs are only sampled.")
        else:
            builder.assurance = ASSURANCE_TESTED
            builder.notes.append("Verified means no counterexample was found by the stated seeded search. It is not a proof of correctness.")
        builder.quality = {
            "deterministic_validators": True, "hash_pinned_inputs": True, "independently_reproduced": bool(identical),
            "adversarial_coverage": any(c["origin"].split(":")[0] in ("adversarial", "challenge", "exhaustive") for c in cases),
            "isolated_execution": True,
        }
        bundle = {
            "spec_id": spec.id, "function": candidate.function, "entry_file": candidate.entry_file,
            "candidate": candidate.files, "oracle": ({"files": spec.oracle.files, "function": spec.oracle.function,
                                                      "entry_file": spec.oracle.entry_file}
                                                     if spec.oracle and spec.oracle_trust == "trusted" else None),
            "cases": [{"id": c["id"], "origin": c["origin"], "args": c["args"],
                       **({"expected": c["expected"]} if "expected" in c else {})} for c in cases],
        }
        return builder.build(), bundle
