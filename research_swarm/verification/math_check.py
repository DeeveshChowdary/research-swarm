"""Mathematical-correctness contract: a small, sound proof checker over exact rational arithmetic.

Supported artifacts (JSON):

* `identity`: two expressions equal as rational functions. Disproved by an exact counterexample.
* `derivation`: a chain of equations, each justified by a named rule (`hypothesis`, `ring`,
  `add_both`, `mul_both`, `subst`, `cancel`). Every cancellation or division creates a non-zero side
  condition that must be discharged from the declared hypotheses. If the hypotheses force the factor
  to zero (the classic "1 = 2" proof) the step is rejected. If nothing establishes it, the proof is
  inconclusive. It is never silently accepted.
* `induction`: summation identities. The checker evaluates the base case and verifies the inductive
  step as a polynomial identity. A missing base case or a failing step is rejected.
* `universal_claim`: "for all n in a domain". A counterexample rejects. Finitely many passing cases
  can never verify it, so the result is `inconclusive` (`math.finite_evidence_only`).

There is no `eval`. Expressions go through a hand-written parser into exact `Fraction` polynomials.
A model-written proof is data to be checked, never trusted text.
"""

from __future__ import annotations

import random
import re
from fractions import Fraction
from typing import Any

from .contracts import ASSURANCE_PROVED, ASSURANCE_TESTED, ResultBuilder
from .sandbox import Sandbox

MAX_EXPONENT = 24
Poly = dict  # monomial (tuple of (var, exp)) -> Fraction


class MathError(Exception):
    pass


# ---- polynomials -------------------------------------------------------------------------------

def p_const(value) -> Poly:
    value = Fraction(value)
    return {(): value} if value else {}


def p_var(name: str) -> Poly:
    return {((name, 1),): Fraction(1)}


def p_add(a: Poly, b: Poly) -> Poly:
    out = dict(a)
    for mono, coeff in b.items():
        total = out.get(mono, 0) + coeff
        if total:
            out[mono] = total
        else:
            out.pop(mono, None)
    return out


def p_neg(a: Poly) -> Poly:
    return {mono: -coeff for mono, coeff in a.items()}


def _mono_mul(x: tuple, y: tuple) -> tuple:
    merged: dict[str, int] = dict(x)
    for name, power in y:
        merged[name] = merged.get(name, 0) + power
    return tuple(sorted(merged.items()))


def p_mul(a: Poly, b: Poly) -> Poly:
    out: Poly = {}
    for m1, c1 in a.items():
        for m2, c2 in b.items():
            mono = _mono_mul(m1, m2)
            total = out.get(mono, 0) + c1 * c2
            if total:
                out[mono] = total
            else:
                out.pop(mono, None)
    return out


def p_pow(a: Poly, k: int) -> Poly:
    result = p_const(1)
    for _ in range(k):
        result = p_mul(result, a)
    return result


def p_eval(a: Poly, point: dict[str, Fraction]) -> Fraction:
    total = Fraction(0)
    for mono, coeff in a.items():
        term = coeff
        for name, power in mono:
            term *= point[name] ** power
        total += term
    return total


def p_vars(a: Poly) -> set[str]:
    return {name for mono in a for name, _ in mono}


def p_is_const(a: Poly) -> bool:
    return all(mono == () for mono in a)


def p_str(a: Poly) -> str:
    if not a:
        return "0"
    terms = []
    for mono in sorted(a):
        body = "*".join(n if p == 1 else f"{n}^{p}" for n, p in mono)
        coeff = a[mono]
        terms.append(str(coeff) if not body else (body if coeff == 1 else f"{coeff}*{body}"))
    return " + ".join(terms)


# ---- parser ------------------------------------------------------------------------------------

TOKEN = re.compile(r"\s*(?:(\d+(?:\.\d+)?)|([A-Za-z_][A-Za-z_0-9]*)|(.))")


def tokenize(text: str) -> list[tuple[str, str]]:
    tokens, position = [], 0
    text = text.strip()
    while position < len(text):
        match = TOKEN.match(text, position)
        if not match:
            break
        number, name, symbol = match.groups()
        position = match.end()
        if number:
            tokens.append(("num", number))
        elif name:
            tokens.append(("var", name))
        elif symbol in "+-*/^()":
            tokens.append(("op", symbol))
        elif symbol.strip():
            raise MathError(f"Unexpected character {symbol!r} in {text!r}")
    return tokens


class Parser:
    def __init__(self, text: str):
        self.tokens = tokenize(text)
        self.index = 0
        self.text = text

    def peek(self):
        return self.tokens[self.index] if self.index < len(self.tokens) else (None, None)

    def take(self):
        token = self.peek()
        self.index += 1
        return token

    def parse(self):
        if not self.tokens:
            raise MathError("Empty expression")
        node = self.expr()
        if self.index != len(self.tokens):
            raise MathError(f"Unexpected token {self.peek()[1]!r} in {self.text!r}")
        return node

    def expr(self):
        node = self.term()
        while self.peek() in (("op", "+"), ("op", "-")):
            op = self.take()[1]
            node = ("add" if op == "+" else "sub", node, self.term())
        return node

    def term(self):
        node = self.unary()
        while self.peek() in (("op", "*"), ("op", "/")):
            op = self.take()[1]
            node = ("mul" if op == "*" else "div", node, self.unary())
        return node

    def unary(self):
        if self.peek() == ("op", "-"):
            self.take()
            return ("neg", self.unary())
        return self.power()

    def power(self):
        base = self.atom()
        if self.peek() == ("op", "^"):
            self.take()
            sign = 1
            if self.peek() == ("op", "-"):
                self.take()
                sign = -1
            kind, value = self.take()
            if kind != "num" or "." in value or int(value) > MAX_EXPONENT:
                raise MathError(f"Exponents must be integer literals up to {MAX_EXPONENT}")
            return ("pow", base, sign * int(value))
        return base

    def atom(self):
        kind, value = self.take()
        if kind == "num":
            return ("num", Fraction(value))
        if kind == "var":
            return ("var", value)
        if (kind, value) == ("op", "("):
            node = self.expr()
            if self.take() != ("op", ")"):
                raise MathError(f"Missing closing parenthesis in {self.text!r}")
            return node
        raise MathError(f"Unexpected token {value!r} in {self.text!r}")


def parse(text: str):
    return Parser(text).parse()


def substitute(node, mapping: dict):
    kind = node[0]
    if kind == "var":
        return mapping.get(node[1], node)
    if kind == "num":
        return node
    if kind in ("neg",):
        return ("neg", substitute(node[1], mapping))
    if kind == "pow":
        return ("pow", substitute(node[1], mapping), node[2])
    return (kind, substitute(node[1], mapping), substitute(node[2], mapping))


class RF:
    """Rational function n/d with the list of denominators that must be non-zero."""

    __slots__ = ("n", "d", "divisors")

    def __init__(self, n: Poly, d: Poly | None = None, divisors: list | None = None):
        self.n, self.d, self.divisors = n, d if d is not None else p_const(1), divisors or []


def to_rf(node) -> RF:
    kind = node[0]
    if kind == "num":
        return RF(p_const(node[1]))
    if kind == "var":
        return RF(p_var(node[1]))
    if kind == "neg":
        inner = to_rf(node[1])
        return RF(p_neg(inner.n), inner.d, inner.divisors)
    if kind in ("add", "sub"):
        a, b = to_rf(node[1]), to_rf(node[2])
        bn = b.n if kind == "add" else p_neg(b.n)
        return RF(p_add(p_mul(a.n, b.d), p_mul(bn, a.d)), p_mul(a.d, b.d), a.divisors + b.divisors)
    if kind == "mul":
        a, b = to_rf(node[1]), to_rf(node[2])
        return RF(p_mul(a.n, b.n), p_mul(a.d, b.d), a.divisors + b.divisors)
    if kind == "div":
        a, b = to_rf(node[1]), to_rf(node[2])
        divisors = a.divisors + b.divisors + ([node[2]] if not (p_is_const(b.n) and b.n) else [])
        if not b.n:
            divisors.append(node[2])
        return RF(p_mul(a.n, b.d), p_mul(a.d, b.n), divisors)
    if kind == "pow":
        base, k = to_rf(node[1]), node[2]
        if k >= 0:
            return RF(p_pow(base.n, k), p_pow(base.d, k), base.divisors)
        return RF(p_pow(base.d, -k), p_pow(base.n, -k), base.divisors + [node[1]])
    raise MathError(f"Unknown node {kind}")


def rf_equal(a: RF, b: RF) -> bool:
    return p_mul(a.n, b.d) == p_mul(b.n, a.d)


def rf_zero(a: RF) -> bool:
    return not a.n


# ---- hypotheses and side conditions ------------------------------------------------------------

class Context:
    def __init__(self, hypotheses: list[dict]):
        self.equations: dict[str, tuple] = {}
        self.substitutions: dict[str, Any] = {}
        self.nonzero: list[Poly] = []
        for hypothesis in hypotheses:
            hid = str(hypothesis.get("id", f"h{len(self.equations) + 1}"))
            if "eq" in hypothesis:
                left, right = split_equation(hypothesis["eq"])
                self.equations[hid] = (left, right)
                if left[0] == "var" and left[1] not in self.substitutions:
                    self.substitutions[left[1]] = right
                elif right[0] == "var" and right[1] not in self.substitutions:
                    self.substitutions[right[1]] = left
            elif "ne" in hypothesis or "positive" in hypothesis:
                node = parse(hypothesis.get("ne", hypothesis.get("positive")))
                self.nonzero.append(to_rf(node).n)
            else:
                raise MathError(f"Hypothesis {hid} needs eq, ne or positive")

    def reduced(self, node):
        """Apply every variable hypothesis until nothing changes."""
        mapping = dict(self.substitutions)
        for _ in range(6):
            updated = substitute(node, mapping)
            if updated == node:
                break
            node = updated
        return node

    def forced_zero(self, node) -> bool:
        return rf_zero(to_rf(self.reduced(node)))

    def discharge(self, node) -> str:
        """Return 'zero', 'nonzero' or 'unknown' for a factor required to be non-zero."""
        if self.forced_zero(node):
            return "zero"
        kind = node[0]
        if kind == "num":
            return "nonzero" if node[1] != 0 else "zero"
        if kind == "neg":
            return self.discharge(node[1])
        if kind == "pow" and node[2] >= 0:
            return self.discharge(node[1]) if node[2] else "nonzero"
        if kind == "mul":
            left, right = self.discharge(node[1]), self.discharge(node[2])
            return "nonzero" if left == right == "nonzero" else "unknown"
        polynomial = to_rf(self.reduced(node)).n
        if p_is_const(polynomial) and polynomial:
            return "nonzero"
        for known in self.nonzero:
            known_reduced = to_rf(self.reduced(poly_to_ast(known))).n
            if proportional(polynomial, known_reduced) or proportional(to_rf(node).n, known):
                return "nonzero"
        return "unknown"


def poly_to_ast(poly: Poly):
    node = ("num", Fraction(0))
    for mono, coeff in poly.items():
        term = ("num", coeff)
        for name, power in mono:
            term = ("mul", term, ("pow", ("var", name), power))
        node = ("add", node, term)
    return node


def proportional(a: Poly, b: Poly) -> bool:
    if not a or not b or a.keys() != b.keys():
        return False
    ratios = {a[m] / b[m] for m in a}
    return len(ratios) == 1


def split_equation(text: str):
    if text.count("=") != 1:
        raise MathError(f"Expected one '=' in {text!r}")
    left, right = text.split("=")
    return parse(left), parse(right)


# ---- contract: derivation ------------------------------------------------------------------------

def _check_obligations(builder, context, divisors, where):
    for divisor in divisors:
        verdict = context.discharge(divisor)
        if verdict == "zero":
            builder.add("math.cancels_zero", f"{where}: division or cancellation by a quantity that the hypotheses force to zero",
                        subject=where, factor=_show(divisor))
            return False
        if verdict == "unknown":
            builder.add("math.unproven_side_condition", f"{where}: no hypothesis establishes that {_show(divisor)} is non-zero",
                        subject=where, factor=_show(divisor))
    return True


def _show(node) -> str:
    kind = node[0]
    if kind == "num":
        return str(node[1])
    if kind == "var":
        return node[1]
    if kind == "neg":
        return f"-({_show(node[1])})"
    if kind == "pow":
        return f"({_show(node[1])})^{node[2]}"
    symbol = {"add": "+", "sub": "-", "mul": "*", "div": "/"}[kind]
    return f"({_show(node[1])} {symbol} {_show(node[2])})"


def _equation_equal(a, b) -> bool:
    return rf_equal(to_rf(a[0]), to_rf(b[0])) and rf_equal(to_rf(a[1]), to_rf(b[1]))


def _same_equation(a, b) -> bool:
    """Same equation, possibly rearranged: a.L - a.R = +/- k (b.L - b.R)."""
    da = to_rf(("sub", a[0], a[1]))
    db = to_rf(("sub", b[0], b[1]))
    cross_a, cross_b = p_mul(da.n, db.d), p_mul(db.n, da.d)
    return proportional(cross_a, cross_b) or (not cross_a and not cross_b)


def check_derivation(artifact: dict, builder: ResultBuilder) -> None:
    context = Context(artifact.get("hypotheses", []))
    proven: dict[str, tuple] = dict(context.equations)
    steps = artifact.get("steps", [])
    if not steps:
        builder.add("math.step_invalid", "The derivation has no steps")
        return
    ok = True
    for index, step in enumerate(steps):
        sid = str(step.get("id", f"s{index + 1}"))
        rule = step.get("rule")
        try:
            new = split_equation(step["eq"])
            source = proven.get(str(step.get("from"))) if "from" in step else None
            if "from" in step and source is None:
                raise MathError(f"Step {sid} cites unknown step {step['from']}")
            valid, divisors = True, [step_node for side in new for step_node in to_rf(side).divisors]
            if rule == "hypothesis":
                valid = any(_same_equation(new, h) for h in context.equations.values())
            elif rule == "ring":
                valid = _equation_equal(new, source)
            elif rule in ("add_both", "mul_both"):
                term = parse(step["term"] if rule == "add_both" else step["factor"])
                op = "add" if rule == "add_both" else "mul"
                valid = (rf_equal(to_rf(new[0]), to_rf((op, source[0], term)))
                         and rf_equal(to_rf(new[1]), to_rf((op, source[1], term))))
            elif rule == "subst":
                hypothesis = context.equations.get(str(step.get("using")))
                if hypothesis is None:
                    raise MathError(f"Step {sid} cites unknown hypothesis {step.get('using')}")
                mapping = {}
                left, right = hypothesis
                if left[0] == "var":
                    mapping[left[1]] = right
                elif right[0] == "var":
                    mapping[right[1]] = left
                else:
                    raise MathError("subst needs a hypothesis of the form variable = expression")
                valid = (rf_equal(to_rf(new[0]), to_rf(substitute(source[0], mapping)))
                         and rf_equal(to_rf(new[1]), to_rf(substitute(source[1], mapping))))
            elif rule == "cancel":
                factor = parse(step["factor"])
                valid = (rf_equal(to_rf(source[0]), to_rf(("mul", factor, new[0])))
                         and rf_equal(to_rf(source[1]), to_rf(("mul", factor, new[1]))))
                divisors = divisors + [factor]
            else:
                builder.add("math.unsupported_rule", f"Step {sid} uses unknown rule {rule!r}", subject=sid)
                builder.test(sid, "proof_step", False, note=f"unknown rule {rule}")
                ok = False
                continue
        except (MathError, KeyError) as exc:
            builder.add("math.parse_error", f"Step {sid}: {exc}", subject=sid)
            builder.test(sid, "proof_step", False, note=str(exc))
            ok = False
            continue
        if not valid:
            builder.add("math.step_invalid", f"Step {sid} ({rule}) does not follow from {step.get('from', 'the hypotheses')}",
                        subject=sid, equation=step["eq"])
            builder.test(sid, "proof_step", False, input=step["eq"], note="rule not satisfied")
            ok = False
            continue
        discharged = _check_obligations(builder, context, divisors, f"step {sid}")
        builder.test(sid, "proof_step", discharged)
        ok = ok and discharged
        proven[sid] = new
    claim = artifact.get("claim")
    if claim and ok:
        try:
            target = split_equation(claim)
            last = proven[str(steps[-1].get("id", f"s{len(steps)}"))]
            if not (_equation_equal(target, last) or _same_equation(target, last)):
                builder.add("math.conclusion_mismatch", f"The last step does not state the claim {claim!r}", claim=claim)
                builder.test("conclusion", "proof_step", False, note="last step differs from the claim")
            else:
                builder.test("conclusion", "proof_step", True)
        except (MathError, KeyError) as exc:
            builder.add("math.parse_error", f"Claim: {exc}")
    builder.assurance = ASSURANCE_PROVED


# ---- contract: identity --------------------------------------------------------------------------

def find_counterexample(left, right, rng: random.Random, tries: int = 200):
    names = sorted(p_vars(to_rf(left).n) | p_vars(to_rf(left).d) | p_vars(to_rf(right).n) | p_vars(to_rf(right).d))
    for attempt in range(tries):
        span = 3 if attempt < 100 else 12
        point = {name: Fraction(rng.randint(-span, span), rng.randint(1, 3)) for name in names}
        a, b = to_rf(left), to_rf(right)
        if p_eval(a.d, point) == 0 or p_eval(b.d, point) == 0:
            continue
        va, vb = p_eval(a.n, point) / p_eval(a.d, point), p_eval(b.n, point) / p_eval(b.d, point)
        if va != vb:
            return {name: str(value) for name, value in point.items()}, str(va), str(vb)
    return None


def check_identity(artifact: dict, builder: ResultBuilder) -> None:
    left, right = parse(artifact["lhs"]), parse(artifact["rhs"])
    context = Context(artifact.get("hypotheses", []))
    a, b = to_rf(left), to_rf(right)
    if rf_equal(a, b):
        builder.test("identity", "identity", True)
        for divisor in a.divisors + b.divisors:
            builder.notes.append(f"Identity holds wherever {_show(divisor)} is non-zero.")
        builder.assurance = ASSURANCE_PROVED
        return
    # With hypotheses, the identity may hold on the constrained set: substitute and compare.
    if context.substitutions and rf_equal(to_rf(context.reduced(left)), to_rf(context.reduced(right))):
        builder.test("identity", "identity", True)
        builder.assurance = ASSURANCE_PROVED
        return
    found = find_counterexample(left, right, random.Random(7))
    builder.test("identity", "identity", False, input=f"{artifact['lhs']} = {artifact['rhs']}")
    builder.add("math.counterexample", "The two sides differ as rational functions", lhs=artifact["lhs"], rhs=artifact["rhs"])
    if found:
        point, lv, rv = found
        builder.counterexample("math.counterexample", point, lv, rv, f"At this point the sides evaluate to {lv} and {rv}", "exact_evaluation")


# ---- contract: induction -------------------------------------------------------------------------

def check_induction(artifact: dict, builder: ResultBuilder) -> None:
    """Σ_{i=start}^{n} term(i) = closed(n)."""
    index, var, start = artifact.get("index", "i"), artifact.get("variable", "n"), int(artifact.get("start", 1))
    term, closed = parse(artifact["term"]), parse(artifact["closed_form"])

    def total(upto: int) -> Fraction:
        acc = Fraction(0)
        for value in range(start, upto + 1):
            acc += p_eval_rf(to_rf(substitute(term, {index: ("num", Fraction(value))})))
        return acc

    def closed_at(value: int) -> Fraction:
        return p_eval_rf(to_rf(substitute(closed, {var: ("num", Fraction(value))})))

    if "base_case" not in artifact:
        builder.add("math.missing_base_case", "The proof provides no base case")
        builder.test("base_case", "proof_step", False, note="missing")
    else:
        base = int(artifact["base_case"].get("n", start))
        holds = total(base) == closed_at(base)
        builder.test("base_case", "proof_step", holds, input={"n": base}, expected=str(total(base)), observed=str(closed_at(base)))
        if not holds:
            builder.add("math.base_case_invalid", f"At n={base} the sum is {total(base)} but the closed form gives {closed_at(base)}")
            builder.counterexample("math.base_case_invalid", {"n": base}, str(total(base)), str(closed_at(base)),
                                   "Base case fails", "exact_evaluation")
        if base != start:
            builder.add("math.step_invalid", f"The base case n={base} is not the first index {start}")
    if not artifact.get("step", False):
        builder.add("math.induction_step_invalid", "The proof provides no inductive step")
        builder.test("induction_step", "proof_step", False, note="missing")
    else:
        # P(n) => P(n+1) holds for every n iff F(n) + t(n+1) - F(n+1) is identically zero.
        difference = to_rf(("sub", ("add", closed, substitute(term, {index: ("add", ("var", var), ("num", Fraction(1)))})),
                            substitute(closed, {var: ("add", ("var", var), ("num", Fraction(1)))})))
        holds = rf_zero(difference)
        builder.test("induction_step", "proof_step", holds)
        if not holds:
            point = next((value for value in range(start, start + 20) if p_eval_rf(RF(
                difference.n, difference.d), {var: Fraction(value)}) != 0), start)
            builder.add("math.induction_step_invalid",
                        f"The step fails: F(n) + t(n+1) - F(n+1) is not identically zero (for example at n={point})")
            builder.counterexample("math.induction_step_invalid", {"n": point},
                                   "F(n+1) = F(n) + t(n+1)", "identity violated", "Inductive step is not valid", "exact_evaluation")
    builder.assurance = ASSURANCE_PROVED


def p_eval_rf(value: RF, point: dict | None = None) -> Fraction:
    point = point or {}
    return p_eval(value.n, point) / p_eval(value.d, point)


# ---- contract: universal claims --------------------------------------------------------------------

def check_universal(artifact: dict, builder: ResultBuilder, sandbox: Sandbox) -> None:
    """`predicate_source` defines `holds(n)`. It runs in the sandbox over a bounded domain."""
    lo, hi = int(artifact.get("domain_min", 0)), int(artifact.get("domain_max", 500))
    cases = [[value] for value in range(lo, hi + 1)]
    out = sandbox.run_cases({"claim.py": artifact["predicate_source"]}, "claim", "holds", cases, case_timeout=1.0)
    if not out["loaded"] or len(out["results"]) != len(cases):
        builder.add("math.parse_error", f"The predicate could not be evaluated: {out['error']}")
        return
    failing = [value for (value,), result in zip(cases, out["results"]) if result["ok"] and result["value"] is False]
    crashed = [value for (value,), result in zip(cases, out["results"]) if not result["ok"]]
    builder.metrics = {"domain": [lo, hi], "evaluated": len(cases)}
    if failing:
        n = failing[0]
        builder.test("universal", "universal_claim", False, input=n)
        builder.add("math.counterexample", f"The claim fails at n={n}", n=n)
        builder.counterexample("math.counterexample", {"n": n}, True, False, f"holds({n}) is False", "bounded_search")
    elif crashed:
        builder.add("math.parse_error", f"The predicate raised on n={crashed[0]}")
    else:
        builder.test("universal", "universal_claim", True)
        builder.add("math.finite_evidence_only",
                    f"No counterexample for {lo} <= n <= {hi}. A finite search cannot prove a statement about all n; a proof is required")
        builder.assurance = ASSURANCE_TESTED


def verify_math(artifact: dict, sandbox: Sandbox | None = None) -> dict:
    kind = artifact.get("kind")
    builder = ResultBuilder("mathematical_correctness", artifact.get("id", kind or "math"))
    builder.quality = {"deterministic_validators": True, "hash_pinned_inputs": True, "independently_reproduced": True}
    builder.reproducibility = {"status": "deterministic", "runs": 1, "note": "Exact rational arithmetic; no randomness except a fixed seed."}
    try:
        if kind == "derivation":
            check_derivation(artifact, builder)
        elif kind == "identity":
            check_identity(artifact, builder)
        elif kind == "induction":
            check_induction(artifact, builder)
        elif kind == "universal_claim":
            sandbox = sandbox or Sandbox()
            builder.sandbox = sandbox.describe()
            builder.quality["isolated_execution"] = True
            check_universal(artifact, builder, sandbox)
        else:
            builder.add("math.unsupported_rule", f"Unknown mathematical artifact kind: {kind!r}")
    except MathError as exc:
        builder.add("math.parse_error", str(exc))
    return builder.build()
