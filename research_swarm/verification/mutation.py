"""Mutation analysis: how much of an unseen defect population does each test-generation strategy catch?

The hand-written bugs in `cases/code_problems.py` were chosen by a person who also built the generators, so a perfect score
on them says little. Here the defects come from a mechanical source instead: every correct implementation is mutated by an
AST operator (flip a comparison, swap an arithmetic operator, shift a constant by one, flip and/or, drop a `not`).

A mutant may be equivalent to the original, so "undetected" is ambiguous. An independent battery separates the cases: a
large, differently salted run (2000 uniform random inputs plus the exhaustive small scope, checked against the trusted
oracle). Mutants the battery kills are *non-equivalent* and form the denominator. Mutants it cannot kill are reported as
`survivors` and excluded, which can only flatter the strategies being measured if a survivor is a real but very rare defect.
"""

from __future__ import annotations

import ast
import copy
import json
import random
from dataclasses import replace
from pathlib import Path

from .cases.code_problems import problems
from .code_check import CodeVerifier, Implementation
from .sandbox import Sandbox

SWAPS = {
    ast.Lt: ast.LtE, ast.LtE: ast.Lt, ast.Gt: ast.GtE, ast.GtE: ast.Gt, ast.Eq: ast.NotEq, ast.NotEq: ast.Eq,
    ast.Add: ast.Sub, ast.Sub: ast.Add, ast.Mult: ast.Add, ast.FloorDiv: ast.Mod, ast.Mod: ast.FloorDiv,
    ast.And: ast.Or, ast.Or: ast.And,
}

STRATEGIES = {
    "examples-only": ("examples",),
    "random-only": ("examples", "random"),
    "adversarial-only": ("examples", "edge", "adversarial"),
    "full": ("examples", "edge", "regression", "challenge", "random", "adversarial", "exhaustive"),
}


def _sites(tree: ast.AST) -> list[tuple[ast.AST, str, int | None]]:
    """(node, kind, index) for every place an operator can be applied."""
    sites = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Compare):
            for i, op in enumerate(node.ops):
                if type(op) in SWAPS:
                    sites.append((node, "cmp", i))
        elif isinstance(node, (ast.BinOp, ast.BoolOp)):
            if type(node.op) in SWAPS:
                sites.append((node, "op", None))
        elif isinstance(node, ast.AugAssign) and type(node.op) in SWAPS:
            sites.append((node, "aug", None))
        elif isinstance(node, ast.Constant) and isinstance(node.value, int) and not isinstance(node.value, bool):
            sites.append((node, "const+", None))
            sites.append((node, "const-", None))
        elif isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not):
            sites.append((node, "not", None))
    return sites


def mutants(source: str, limit: int, seed: int) -> list[tuple[str, str]]:
    """Up to `limit` distinct (description, mutated source) pairs, sampled with a fixed seed."""
    tree = ast.parse(source)
    count = len(_sites(tree))
    seen = {ast.unparse(tree)}
    found = []
    order = list(range(count))
    random.Random(seed).shuffle(order)
    for index in order:
        clone = copy.deepcopy(tree)
        node, kind, i = _sites(clone)[index]
        line = getattr(node, "lineno", 0)
        if kind == "cmp":
            node.ops[i] = SWAPS[type(node.ops[i])]()
        elif kind in ("op", "aug"):
            node.op = SWAPS[type(node.op)]()
        elif kind == "const+":
            node.value += 1
        elif kind == "const-":
            node.value -= 1
        elif kind == "not":
            ast.copy_location(node.operand, node)
            clone = _replace_node(clone, node, node.operand)
        text = ast.unparse(clone)
        if text in seen:
            continue
        seen.add(text)
        found.append((f"{kind}@line{line}", text))
        if len(found) >= limit:
            break
    return found


def _replace_node(tree: ast.AST, old: ast.AST, new: ast.AST) -> ast.AST:
    class Swap(ast.NodeTransformer):
        def visit(self, node):
            return new if node is old else self.generic_visit(node)
    return Swap().visit(tree)


def run_mutation(per_problem: int = 6, seed: int = 20260101, out: Path | str | None = None, sandbox: Sandbox | None = None,
                 only: set[str] | None = None, progress=None) -> dict:
    sandbox = sandbox or Sandbox()
    verifier = CodeVerifier(sandbox)
    rows, survivors = [], []
    for problem in problems():
        if only and problem.id not in only:
            continue
        battery_spec = replace(problem.spec, salt="battery", random_cases=2000, adversarial_cases=0, case_timeout=2.0)
        spec = replace(problem.spec, case_timeout=2.0)
        pool = [(f"{name}:{desc}", text) for name, source in problem.correct.items() for desc, text in mutants(source, per_problem, seed)]
        for description, text in pool:
            impl = Implementation("mutant", {"solution.py": text}, function=problem.function)
            report, _ = verifier.verify(battery_spec, impl, strategies=("examples", "random", "exhaustive"))
            if report["status"] != "rejected":
                survivors.append({"problem": problem.id, "mutant": description, "status": report["status"], "source": text})
                continue
            row = {"problem": problem.id, "split": problem.split, "mutant": description, "source": text}
            for name, strategies in STRATEGIES.items():
                result, _ = verifier.verify(spec, impl, strategies=strategies)
                row[name] = result["status"] == "rejected"
            rows.append(row)
            if progress:
                progress(f"{problem.id} {description}: " + " ".join(f"{n}={int(row[n])}" for n in STRATEGIES))
    summary = {"non_equivalent_mutants": len(rows), "survivors_excluded": len(survivors), "kill_rate": {}, "kill_rate_by_split": {}}
    for name in STRATEGIES:
        summary["kill_rate"][name] = round(sum(r[name] for r in rows) / len(rows), 4) if rows else None
        for split in ("dev", "heldout"):
            subset = [r for r in rows if r["split"] == split]
            summary["kill_rate_by_split"].setdefault(split, {})[name] = round(sum(r[name] for r in subset) / len(subset), 4) if subset else None
    summary["missed_by_full"] = [{"problem": r["problem"], "mutant": r["mutant"], "source": r["source"]} for r in rows if not r["full"]]
    result = {"schema": "research-swarm.mutation-analysis/v1", "seed": seed, "per_problem": per_problem, "summary": summary,
              "rows": rows, "survivors": survivors}
    if out:
        path = Path(out) / "mutation.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(result, indent=2, sort_keys=True) + "\n")
    return result


def format_report(result: dict) -> str:
    s = result["summary"]
    lines = [f"Mutants killed by the independent battery (non-equivalent): {s['non_equivalent_mutants']}; survivors excluded: "
             f"{s['survivors_excluded']}", "", f"{'strategy':18} {'all':>7} {'dev':>7} {'heldout':>8}"]
    for name in STRATEGIES:
        def pct(value):
            return "  n/a" if value is None else f"{100 * value:5.1f}%"
        lines.append(f"{name:18} {pct(s['kill_rate'][name]):>7} {pct(s['kill_rate_by_split']['dev'][name]):>7} "
                     f"{pct(s['kill_rate_by_split']['heldout'][name]):>8}")
    lines += ["", f"Non-equivalent mutants the full pipeline missed: {len(s['missed_by_full'])}"]
    lines += [f"  {m['problem']} {m['mutant']}" for m in s["missed_by_full"]]
    return "\n".join(lines)


def main(out: str | None = None, per_problem: int = 6) -> int:
    result = run_mutation(per_problem, out=out, progress=lambda message: print(message, flush=True))
    print(format_report(result))
    return 0
