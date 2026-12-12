"""Demo: longest strictly increasing subsequence (LIS) with competing implementations and an injected error.

Three scripted participants stand in for models. No network or paid resource is used, so the demo is
reproducible byte for byte. The same roles accept real models through `GatewayClient`.

* `model-alpha` writes the fast O(n log n) patience-sorting version with a subtle bug: `bisect_right`
  admits equal elements, so it computes the longest *non-decreasing* subsequence. It passes every
  published example.
* `model-gamma` writes the plain O(n^2) dynamic program and is correct.
* `model-beta` is the independent challenger. It proposes inputs only.
* `model-delta` is a reviewer that approves everything. Its opinion is recorded and never counted.
"""

from __future__ import annotations

import json
from dataclasses import replace
from itertools import product
from pathlib import Path

from .code_check import CodeSpec, CodeVerifier, Implementation, Property
from .generators import Args, Ints, ListOf
from .sandbox import Sandbox
from .store import ReportStore
from .supervisor import AcceptancePolicy, ModelOpinion
from .workflow import ModelChallenger, ModelWorker, ScriptedClient, Task, VerificationWorkflow

STATEMENT = ("Implement lis(a): the length of the longest strictly increasing subsequence of the list of integers a. "
             "A subsequence keeps order but may skip elements; 'strictly' means equal values cannot both be used.")

ORACLE = '''
def lis(a):
    best = [1] * len(a)
    for i in range(len(a)):
        for j in range(i):
            if a[j] < a[i] and best[j] + 1 > best[i]:
                best[i] = best[j] + 1
    return max(best) if a else 0
'''

PATIENCE_BUGGY = '''
from bisect import bisect_right


def lis(a):
    tails = []
    for x in a:
        i = bisect_right(tails, x)
        if i == len(tails):
            tails.append(x)
        else:
            tails[i] = x
    return len(tails)
'''

PATIENCE_FIXED = PATIENCE_BUGGY.replace("bisect_right", "bisect_left")

QUADRATIC = '''
def lis(a):
    n = len(a)
    best = [1] * n
    for i in range(n):
        for j in range(i):
            if a[j] < a[i] and best[j] + 1 > best[i]:
                best[i] = best[j] + 1
    return max(best) if n else 0
'''


def small_scope():
    for length in range(0, 7):
        for values in product(range(3), repeat=length):
            yield [list(values)]


def build_spec() -> CodeSpec:
    return CodeSpec(
        id="lis", function="lis", inputs=Args(ListOf(Ints(-10**6, 10**6), 0, 18)), max_size=18,
        examples=[([[10, 9, 2, 5, 3, 7, 101, 18]], 4), ([[]], 0), ([[1, 2, 3]], 3), ([[5, 4, 3]], 1)],
        edge_cases=[[[7]], [[0, 0, 0, 0]], [[-1, -1, 0, 0]], [[3, 1, 2, 1, 2, 3]]],
        properties=[
            Property("bounded_by_length", lambda args, out: isinstance(out, int) and 0 <= out <= len(args[0])),
            Property("bounded_by_distinct_values", lambda args, out: out <= len(set(args[0]))),
        ],
        oracle=Implementation("textbook-dp", {"solution.py": ORACLE}, function="lis"),
        exhaustive=("all lists of length <= 6 over {0,1,2}", small_scope),
        random_cases=150, adversarial_cases=250, min_cases=100,
    )


def build_task() -> Task:
    return Task(id="lis", title="Longest strictly increasing subsequence", statement=STATEMENT, spec=build_spec())


def _answer(source: str, notes: str) -> str:
    return json.dumps({"files": {"solution.py": source}, "notes": notes})


CHALLENGES = json.dumps({"cases": [
    {"args": [[2, 2, 2, 2]], "rationale": "all equal: strictness matters"},
    {"args": [[1, 3, 3, 4]], "rationale": "a duplicate inside a rising run"},
    {"args": [[5, 4, 3, 2, 1]], "rationale": "strictly decreasing"},
]})


def participants(*, alpha_revises: bool = True):
    alpha_replies = [_answer(PATIENCE_BUGGY, "O(n log n) patience sorting")]
    if alpha_revises:
        alpha_replies.append(_answer(PATIENCE_FIXED, "Use bisect_left so equal values replace a tail instead of extending"))
    alpha = ScriptedClient({"provider": "scripted", "model": "model-alpha"}, alpha_replies)
    gamma = ScriptedClient({"provider": "scripted", "model": "model-gamma"}, [_answer(QUADRATIC, "O(n^2) dynamic programming")])
    beta = ScriptedClient({"provider": "scripted", "model": "model-beta"}, [CHALLENGES])
    return ModelWorker(alpha), ModelWorker(gamma), ModelChallenger(beta)


def approve_everything(task, proposal, report) -> ModelOpinion:
    return ModelOpinion("scripted/model-delta", "approve", "Looks right to me; the published examples all pass.", role="reviewer",
                        subject=task.id)


def run_demo(store: ReportStore | None = None, sandbox: Sandbox | None = None) -> dict:
    """Run the three scenarios. Returns the run records keyed by scenario."""
    task = build_task()
    verifier = CodeVerifier(sandbox)
    results = {}
    scenarios = (
        ("lis-alpha-revised", "Subtle bug found, counterexample returned, revision verified", dict(alpha_revises=True), 3, "alpha"),
        ("lis-gamma-competitor", "Competing O(n^2) implementation verified independently", dict(), 3, "gamma"),
        ("lis-alpha-no-revision", "The same bug with no revision budget: rejected despite a model approval", dict(alpha_revises=False), 0,
         "alpha"),
    )
    for run_id, title, kwargs, rounds, who in scenarios:
        alpha, gamma, challenger = participants(**kwargs)
        policy = AcceptancePolicy(required_contracts=("code_correctness",), max_revision_rounds=rounds)
        workflow = VerificationWorkflow(verifier, policy)
        scenario = replace(task, title=title)
        run = workflow.run(scenario, alpha if who == "alpha" else gamma, challenger, reviewers=[approve_everything], run_id=run_id)
        record = run.to_dict()
        record["group"] = "demo"
        if store:
            store.save_run(run, group="demo")
        results[run_id] = record
    return results


def main(out: str | None = None) -> int:
    store = ReportStore(Path(out)) if out else None
    results = run_demo(store)
    for run_id, record in results.items():
        summary = record["summary"]
        print(f"{run_id:24} {summary['status']:12} rounds={summary['revision_rounds']} tests={summary['tests_passed']}/"
              f"{summary['tests_passed'] + summary['tests_failed']} counterexamples={summary['counterexamples']} "
              f"quality={summary['evidence_quality']} disagreements={len(summary['disagreements'])}")
    return 0
