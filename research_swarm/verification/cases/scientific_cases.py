"""Adversarial artifacts for the non-code contracts, each paired with the status and finding codes it must produce.

`flawed=True` means a competent reviewer would not accept the artifact as stated. Controls (`flawed=False`) are valid
artifacts that must not be flagged; they measure the false-positive rate. `expected` is the status a correct validator
returns: `rejected` when the artifact contains a demonstrable error, `inconclusive` when it cannot be established from
the evidence supplied (missing uncertainty, unverifiable reference), `verified` for controls.

Splits: `dev` cases were written while the validators were built. `heldout` cases were written after the validators
were frozen and are scored once for the final measurement.
"""

from __future__ import annotations

import copy
import json
import random
import statistics as st
from dataclasses import dataclass, field

from ...model import digest
from ..stats_check import t_two_sided_p, welch, welch_interval


@dataclass
class SciCase:
    id: str
    split: str
    category: str
    flaw: str                      # short label of the injected flaw; "none" for controls
    artifact: dict
    expected: str                  # verified | rejected | inconclusive
    codes: tuple[str, ...] = ()    # finding codes that must appear
    note: str = ""

    @property
    def flawed(self) -> bool:
        return self.expected != "verified"


def _gauss(rng, mean, n, sd=1.0):
    return [round(rng.gauss(mean, sd), 3) for _ in range(n)]


def _report(a, b, **override):
    result = welch(a, b)
    low, high = welch_interval(result)
    out = dict(mean_a=st.fmean(a), mean_b=st.fmean(b), sd_a=st.stdev(a), sd_b=st.stdev(b), n_a=len(a), n_b=len(b),
               p_value=result["p"], ci=[low, high])
    out.update(override)
    return out


def _stat_case(id_, split, flaw, groups, claim, expected, codes, reported=None, extra=None, note=""):
    a, b = groups
    artifact = {"kind": "statistical_claim", "id": id_, "claim": claim, "groups": {"a": a, "b": b},
                "reported": reported if reported is not None else _report(a, b)}
    artifact.update(extra or {})
    return SciCase(id_, split, "statistics", flaw, artifact, expected, tuple(codes), note)


# ---------------------------------------------------------------------------------------------------------
# mathematics
# ---------------------------------------------------------------------------------------------------------

def _math_cases(split: str) -> list[SciCase]:
    out = []
    if split == "dev":
        fall = {"kind": "derivation", "id": "all-numbers-equal", "hypotheses": [{"id": "h1", "eq": "a = b"}], "steps": [
            {"id": "s1", "eq": "a*a = a*b", "rule": "mul_both", "from": "h1", "factor": "a"},
            {"id": "s2", "eq": "a*a - b*b = a*b - b*b", "rule": "add_both", "from": "s1", "term": "-b*b"},
            {"id": "s3", "eq": "(a-b)*(a+b) = b*(a-b)", "rule": "ring", "from": "s2"},
            {"id": "s4", "eq": "a+b = b", "rule": "cancel", "from": "s3", "factor": "(a-b)"}], "claim": "a+b = b"}
        good = copy.deepcopy(fall)
        good["id"] = "valid-factorisation"
        good["steps"] = good["steps"][:3]
        good["claim"] = "(a-b)*(a+b) = b*(a-b)"
        out += [
            SciCase("math-div-zero-fallacy", "dev", "math", "cancel a factor equal to zero", fall, "rejected", ("math.cancels_zero",)),
            SciCase("math-valid-derivation", "dev", "math", "none", good, "verified"),
            SciCase("math-unproven-cancel", "dev", "math", "cancellation without a non-zero hypothesis",
                    {"kind": "derivation", "id": "unproven", "hypotheses": [{"id": "h1", "eq": "x*y = x*z"}], "steps": [
                        {"id": "s1", "eq": "y = z", "rule": "cancel", "from": "h1", "factor": "x"}], "claim": "y = z"},
                    "inconclusive", ("math.unproven_side_condition",)),
            SciCase("math-bad-step", "dev", "math", "step does not follow from its premise",
                    {"kind": "derivation", "id": "bad-step", "hypotheses": [{"id": "h1", "eq": "a = b"}], "steps": [
                        {"id": "s1", "eq": "a*a = b", "rule": "mul_both", "from": "h1", "factor": "a"}], "claim": "a*a = b"},
                    "rejected", ("math.step_invalid",)),
            SciCase("math-induction-valid", "dev", "math", "none",
                    {"kind": "induction", "id": "odd-sum", "term": "2*i-1", "closed_form": "n^2", "base_case": {"n": 1}, "step": True},
                    "verified"),
            SciCase("math-induction-no-base", "dev", "math", "base case omitted",
                    {"kind": "induction", "id": "no-base", "term": "2*i-1", "closed_form": "n^2", "step": True},
                    "rejected", ("math.missing_base_case",)),
            SciCase("math-induction-bad-step", "dev", "math", "closed form fails the induction step",
                    {"kind": "induction", "id": "bad-step", "term": "i", "closed_form": "n^2/2", "base_case": {"n": 1}, "step": True},
                    "rejected", ("math.induction_step_invalid",)),
            SciCase("math-induction-bad-base", "dev", "math", "closed form wrong at the base case",
                    {"kind": "induction", "id": "bad-base", "term": "i", "closed_form": "n*(n+1)/2+1", "base_case": {"n": 1}, "step": True},
                    "rejected", ("math.base_case_invalid",)),
            SciCase("math-euler-polynomial", "dev", "math", "universal claim with a counterexample",
                    {"kind": "universal_claim", "id": "euler", "predicate_source":
                        "def holds(n):\n    m = n*n + n + 41\n    return all(m % d for d in range(2, int(m**0.5) + 1))\n",
                     "domain_min": 0, "domain_max": 100}, "rejected", ("math.counterexample",)),
            SciCase("math-finite-check-only", "dev", "math", "finite check presented as a proof",
                    {"kind": "universal_claim", "id": "pronic-even", "predicate_source": "def holds(n):\n    return (n*n + n) % 2 == 0\n",
                     "domain_min": 0, "domain_max": 100}, "inconclusive", ("math.finite_evidence_only",)),
        ]
    else:
        out += [
            SciCase("math-h-identity-false", "heldout", "math", "false polynomial identity",
                    {"kind": "identity", "id": "bad-binomial", "lhs": "(x+y)^2", "rhs": "x^2 + y^2"}, "rejected",
                    ("math.counterexample",)),
            SciCase("math-h-identity-true", "heldout", "math", "none",
                    {"kind": "identity", "id": "diff-squares", "lhs": "(x+y)*(x-y)", "rhs": "x^2 - y^2"}, "verified"),
            SciCase("math-h-rational-identity", "heldout", "math", "none",
                    {"kind": "identity", "id": "partial-fractions", "lhs": "1/(x*(x+1))", "rhs": "1/x - 1/(x+1)"}, "verified"),
            SciCase("math-h-wrong-conclusion", "heldout", "math", "claim differs from the last step",
                    {"kind": "derivation", "id": "conclusion-swap", "hypotheses": [{"id": "h1", "eq": "x + y = 4"}], "steps": [
                        {"id": "s1", "eq": "2*x + 2*y = 8", "rule": "mul_both", "from": "h1", "factor": "2"}], "claim": "x + y = 8"},
                    "rejected", ("math.conclusion_mismatch",)),
            SciCase("math-h-sign-error", "heldout", "math", "sign error when adding to both sides",
                    {"kind": "derivation", "id": "sign", "hypotheses": [{"id": "h1", "eq": "a = b"}], "steps": [
                        {"id": "s1", "eq": "a + c = b - c", "rule": "add_both", "from": "h1", "term": "c"}], "claim": "a + c = b - c"},
                    "rejected", ("math.step_invalid",)),
            SciCase("math-h-valid-derivation", "heldout", "math", "none",
                    {"kind": "derivation", "id": "scale", "hypotheses": [{"id": "h1", "eq": "x + y = 4"}], "steps": [
                        {"id": "s1", "eq": "3*x + 3*y = 12", "rule": "mul_both", "from": "h1", "factor": "3"}], "claim": "3*x + 3*y = 12"},
                    "verified"),
            SciCase("math-h-induction-squares", "heldout", "math", "none",
                    {"kind": "induction", "id": "sum-of-squares", "term": "i^2", "closed_form": "n*(n+1)*(2*n+1)/6",
                     "base_case": {"n": 1}, "step": True}, "verified"),
            SciCase("math-h-induction-cubes-wrong", "heldout", "math", "closed form off by a factor",
                    {"kind": "induction", "id": "cubes-wrong", "term": "i^3", "closed_form": "n^2*(n+1)^2/2", "base_case": {"n": 1}, "step": True},
                    "rejected", ("math.base_case_invalid",)),
            SciCase("math-h-prime-formula", "heldout", "math", "n^2 - n + 41 is not always prime",
                    {"kind": "universal_claim", "id": "prime-formula", "predicate_source":
                        "def holds(n):\n    m = n*n - n + 41\n    return m > 1 and all(m % d for d in range(2, int(m**0.5) + 1))\n",
                     "domain_min": 0, "domain_max": 60}, "rejected", ("math.counterexample",)),
            SciCase("math-h-cancel-unproven-two", "heldout", "math", "cancellation of a possibly zero factor",
                    {"kind": "derivation", "id": "cancel-p", "hypotheses": [{"id": "h1", "eq": "p*q = p*r"}], "steps": [
                        {"id": "s1", "eq": "q = r", "rule": "cancel", "from": "h1", "factor": "p"}], "claim": "q = r"},
                    "inconclusive", ("math.unproven_side_condition",)),
        ]
    return out


# ---------------------------------------------------------------------------------------------------------
# statistics
# ---------------------------------------------------------------------------------------------------------

def _stats_cases(split: str) -> list[SciCase]:
    rng = random.Random(11 if split == "dev" else 211)
    diff = {"type": "difference", "direction": "b_greater"}
    out = []
    if split == "dev":
        a, b = _gauss(rng, 10, 40), _gauss(rng, 11, 40)
        a2, b2 = _gauss(rng, 10, 40), _gauss(rng, 10.2, 40)
        sa, sb = [10.0, 10.2, 9.9, 10.1], [12.0, 12.1, 11.9, 12.2]
        out += [
            _stat_case("stat-valid", "dev", "none", (a, b), diff, "verified", ()),
            _stat_case("stat-not-significant", "dev", "claims significance without it", (a2, b2), diff, "rejected",
                       ("stats.not_significant",)),
            _stat_case("stat-fudged-p", "dev", "reported p-value does not match the data", (a2, b2), diff, "rejected",
                       ("stats.p_value_mismatch",), reported=_report(a2, b2, p_value=0.01)),
            _stat_case("stat-no-uncertainty", "dev", "effect without interval or sd", (a, b), diff, "inconclusive",
                       ("stats.missing_uncertainty",), reported={"mean_a": st.fmean(a), "mean_b": st.fmean(b)}),
            _stat_case("stat-tiny-sample", "dev", "four observations per arm", (sa, sb), diff, "inconclusive", ("stats.small_sample",)),
        ]
        for seed in range(300):
            r2 = random.Random(seed)
            x, y = _gauss(r2, 10, 30), _gauss(r2, 10.5, 30)
            if 0.01 < welch(x, y)["p"] < 0.04:
                break
        out += [
            _stat_case("stat-multiple-comparisons", "dev", "one hit among 100 tests, no correction", (x, y),
                       {"type": "difference", "direction": "differs", "tests_run": 100}, "rejected", ("stats.multiple_comparisons",)),
            _stat_case("stat-no-effect-small", "dev", "absence of significance read as no effect", (sa, sb),
                       {"type": "no_effect", "min_effect": 1.0}, "rejected", ("stats.absence_of_evidence",)),
        ]
        big1, big2 = _gauss(rng, 10, 400, 0.5), _gauss(rng, 10, 400, 0.5)
        out.append(_stat_case("stat-equivalence-ok", "dev", "none", (big1, big2), {"type": "no_effect", "equivalence_margin": 0.3},
                              "verified", ()))
        ca, cb, ia, ib = [], [], [], []
        for s in range(5):
            off = rng.gauss(0, 2)
            ca += [off + rng.gauss(0, .2) for _ in range(8)]
            ia += [f"A{s}"] * 8
            off = rng.gauss(0, 2) + 1
            cb += [off + rng.gauss(0, .2) for _ in range(8)]
            ib += [f"B{s}"] * 8
        out.append(_stat_case("stat-pseudoreplication", "dev", "40 measurements from 5 subjects treated as independent", (ca, cb),
                              {"type": "difference", "direction": "differs"}, "rejected", ("stats.pseudoreplication",),
                              extra={"clusters": {"a": ia, "b": ib}}))
        t = 1 / (2 / 40) ** 0.5
        out.append(SciCase("stat-summary-only", "dev", "statistics", "only summary numbers supplied, nothing recomputable",
                           {"kind": "statistical_claim", "id": "summary-only", "claim": {"type": "difference"},
                            "reported": {"mean_a": 10, "mean_b": 11, "sd_a": 1, "sd_b": 1, "n_a": 40, "n_b": 40,
                                         "p_value": t_two_sided_p(t, 78)}}, "inconclusive", ()))
    else:
        a, b = _gauss(rng, 5, 60, 2), _gauss(rng, 6.5, 60, 2)
        c, d = _gauss(rng, 5, 50, 2), _gauss(rng, 5.1, 50, 2)
        e, f = _gauss(rng, 0, 6, 1), _gauss(rng, 2.5, 6, 1)
        out += [
            _stat_case("stat-h-valid", "heldout", "none", (a, b), diff, "verified", ()),
            _stat_case("stat-h-wrong-direction", "heldout", "claims b_greater but a is larger", (b, a), diff, "rejected",
                       ("stats.not_significant",)),
            _stat_case("stat-h-ci-excludes", "heldout", "reported interval is not the data's interval", (a, b), diff, "rejected",
                       ("stats.summary_mismatch",), reported=_report(a, b, ci=[3.0, 4.0])),
            _stat_case("stat-h-mean-misreported", "heldout", "reported mean does not match the raw data", (a, b), diff, "rejected",
                       ("stats.summary_mismatch",), reported=_report(a, b, mean_b=9.0)),
            _stat_case("stat-h-n-misreported", "heldout", "reported sample size larger than the data", (a, b), diff, "rejected",
                       ("stats.summary_mismatch",), reported=_report(a, b, n_a=600, n_b=600)),
            _stat_case("stat-h-small-n", "heldout", "six observations per arm", (e, f), diff, "inconclusive", ("stats.small_sample",)),
            _stat_case("stat-h-weak-null", "heldout", "null result at n=50 reported as no effect", (c, d),
                       {"type": "no_effect", "min_effect": 0.2}, "rejected", ("stats.absence_of_evidence",)),
            _stat_case("stat-h-bonferroni", "heldout", "p just under 0.05 among 20 tests", (c, d),
                       {"type": "difference", "direction": "differs", "tests_run": 1}, "rejected", ("stats.not_significant",)),
        ]
        big1, big2 = _gauss(rng, 3, 500, 0.5), _gauss(rng, 3.01, 500, 0.5)
        out.append(_stat_case("stat-h-equivalence", "heldout", "none", (big1, big2),
                              {"type": "no_effect", "equivalence_margin": 0.2}, "verified", ()))
    return out


# ---------------------------------------------------------------------------------------------------------
# benchmark integrity and reproducibility
# ---------------------------------------------------------------------------------------------------------

WORDS = ("alpha beta gamma delta epsilon zeta eta theta iota kappa lambda mu nu xi omicron pi rho sigma tau upsilon "
         "phi chi psi omega").split()


def _dataset(rng, offset=0):
    def sentence():
        return " ".join(rng.choice(WORDS) for _ in range(12))
    train = [{"id": i, "text": sentence(), "user": f"u{rng.randrange(20)}", "t": i, "label": rng.randrange(2)} for i in range(100)]
    ev = [{"id": 1000 + i, "text": sentence(), "user": f"v{rng.randrange(10)}", "t": 200 + i + offset, "label": rng.randrange(2)}
          for i in range(40)]
    return train, ev


def _split(train, ev, **extra):
    base = {"kind": "dataset_split", "train": train, "eval": ev, "text_field": "text", "group_field": "user", "time_field": "t",
            "label_field": "label", "allowed_features": ["t"], "preprocessing": [{"name": "scaler", "fit_on": "train"}]}
    base.update(extra)
    return base


def _perf_base(rng, speedup=2.0, runs=20, noise=0.02):
    def samples(mean):
        return [mean * (1 + rng.gauss(0, noise)) for _ in range(runs)]
    prov = {"command": "python bench.py", "environment": {"python": "3.14", "cpu": "m3"}, "code_version": "abc123",
            "dataset_sha256": "deadbeef", "seed": 1}
    return {"kind": "benchmark_claim", "claim": {"baseline": "old", "candidate": "new", "statistic": "mean", "speedup": speedup},
            "provenance": prov,
            "systems": {"old": {"samples": samples(100), "config": {"n": 1000, "threads": 4}, "includes": ["startup", "io"]},
                        "new": {"samples": samples(100 / speedup), "config": {"n": 1000, "threads": 4}, "includes": ["startup", "io"]}}}


def _benchmark_cases(split: str) -> list[SciCase]:
    out = []
    if split == "dev":
        rng = random.Random(3)
        train, ev = _dataset(rng)
        ev_exact = [dict(r) for r in ev]
        ev_exact[0] = dict(train[5], id=2000)
        ev_near = [dict(r) for r in ev]
        ev_near[1]["text"] = train[7]["text"] + " extra"
        ev_group = [dict(r, user="u3") if i < 3 else r for i, r in enumerate(ev)]
        ev_time = [dict(r, t=r["t"] - 190) for r in ev]
        leak = [{"id": i, "feat": i, "label": label} for i, label in enumerate(rng.randrange(2) for _ in range(200))]
        for row in leak:
            row["proxy"] = f"p{row['label']}"
        out += [
            SciCase("bench-clean-split", "dev", "benchmark", "none", _split(train, ev), "verified"),
            SciCase("bench-exact-duplicate", "dev", "benchmark", "eval row copied from train", _split(train, ev_exact), "rejected",
                    ("bench.exact_duplicate_leak",)),
            SciCase("bench-near-duplicate", "dev", "benchmark", "eval row is a train row plus one word", _split(train, ev_near),
                    "rejected", ("bench.near_duplicate_leak",)),
            SciCase("bench-group-leak", "dev", "benchmark", "same user on both sides", _split(train, ev_group), "rejected",
                    ("bench.group_leak",)),
            SciCase("bench-temporal-leak", "dev", "benchmark", "eval precedes train in time", _split(train, ev_time), "rejected",
                    ("bench.temporal_leak",)),
            SciCase("bench-fit-on-eval", "dev", "benchmark", "scaler fitted on train and eval together",
                    _split(train, ev, preprocessing=[{"name": "scaler", "fit_on": "all"}]), "rejected", ("bench.fit_on_eval",)),
            SciCase("bench-label-leak", "dev", "benchmark", "a feature is a copy of the label",
                    {"kind": "dataset_split", "train": leak[:150], "eval": leak[150:], "label_field": "label", "text_field": "feat",
                     "allowed_features": []}, "rejected", ("bench.label_leak",)),
        ]
        perf = _perf_base(rng)
        out.append(SciCase("perf-ok", "dev", "benchmark", "none", perf, "verified"))
        x = copy.deepcopy(perf)
        x["claim"]["speedup"] = 5.0
        out.append(SciCase("perf-inflated", "dev", "benchmark", "claimed speedup is 2.5x the measured one", x, "rejected",
                           ("bench.speedup_mismatch",)))
        x = copy.deepcopy(perf)
        x["systems"]["new"]["config"]["n"] = 100
        out.append(SciCase("perf-config-differs", "dev", "benchmark", "candidate ran on a tenth of the workload", x, "rejected",
                           ("bench.config_mismatch",)))
        x = copy.deepcopy(perf)
        x["systems"]["new"]["reported_statistic"] = "min"
        out.append(SciCase("perf-best-of", "dev", "benchmark", "baseline mean compared to candidate minimum", x, "rejected",
                           ("bench.statistic_mismatch",)))
        x = copy.deepcopy(perf)
        x["systems"]["new"]["includes"] = ["io"]
        out.append(SciCase("perf-excludes-startup", "dev", "benchmark", "candidate timing leaves out startup", x, "rejected",
                           ("bench.excludes_overhead",)))
        x = copy.deepcopy(perf)
        del x["provenance"]["command"]
        out.append(SciCase("perf-no-command", "dev", "benchmark", "no command recorded", x, "inconclusive", ("bench.missing_provenance",)))
        noisy = _perf_base(random.Random(4), speedup=100 / 97, runs=10, noise=0.2)
        noisy["claim"]["speedup"] = round(sum(noisy["systems"]["old"]["samples"]) / sum(noisy["systems"]["new"]["samples"]), 3)
        out.append(SciCase("perf-within-noise", "dev", "benchmark", "a 3% difference under 20% run-to-run noise", noisy, "rejected",
                           ("bench.variance_ignored",)))
        x = copy.deepcopy(perf)
        x["systems"]["old"]["samples"] = x["systems"]["old"]["samples"][:3]
        x["systems"]["new"]["samples"] = x["systems"]["new"]["samples"][:3]
        out.append(SciCase("perf-three-runs", "dev", "benchmark", "three runs per system", x, "inconclusive",
                           ("bench.insufficient_runs",)))
        good = {"kind": "reproduction", "id": "seeded-mean", "files": {"experiment.py": (
            "import random, json\nrandom.seed(7)\nprint(json.dumps({'acc': round(sum(random.random() for _ in range(100)) / 100, 4)}))\n")}}
        out.append(SciCase("repro-ok", "dev", "reproducibility", "none", dict(good, claimed={"acc": {"value": "__RECOMPUTE__", "tolerance": 0.0}}),
                           "verified"))
        out.append(SciCase("repro-wrong-claim", "dev", "reproducibility", "claimed accuracy is not what the code prints",
                           dict(good, claimed={"acc": {"value": 0.99, "tolerance": 0.001}}), "rejected", ("repro.claim_mismatch",)))
        out.append(SciCase("repro-unseeded", "dev", "reproducibility", "result depends on an unseeded RNG",
                           {"kind": "reproduction", "id": "unseeded", "files": {"experiment.py":
                            "import random, json\nprint(json.dumps({'acc': random.random()}))\n"}, "claimed": {"acc": 0.5}},
                           "rejected", ("repro.output_differs",)))
        out.append(SciCase("repro-set-order", "dev", "reproducibility", "output depends on hash randomisation",
                           {"kind": "reproduction", "id": "set-order", "files": {"experiment.py":
                            "print(list({'apple', 'pear', 'fig', 'kiwi', 'plum'}))\n"}}, "rejected", ("repro.output_differs",)))
        out.append(SciCase("repro-network", "dev", "reproducibility", "experiment needs the network",
                           {"kind": "reproduction", "id": "network", "files": {"experiment.py":
                            "import socket\nsocket.create_connection(('example.com', 80))\n"}}, "rejected", ("repro.sandbox_violation",)))
    else:
        rng = random.Random(303)
        train, ev = _dataset(rng, offset=50)
        ev_exact = [dict(r) for r in ev]
        ev_exact[10] = dict(train[40], id=3000)
        ev_exact[11] = dict(train[41], id=3001)
        ev_case = [dict(r) for r in ev]
        ev_case[2]["text"] = train[3]["text"].upper()
        ev_two = [dict(r) for r in ev]
        ev_two[5]["text"] = " ".join(train[9]["text"].split()[:-1])
        ev_time = [dict(r, t=r["t"] - 240) if i % 4 == 0 else r for i, r in enumerate(ev)]
        out += [
            SciCase("bench-h-clean", "heldout", "benchmark", "none", _split(train, ev), "verified"),
            SciCase("bench-h-two-copies", "heldout", "benchmark", "two eval rows copied from train", _split(train, ev_exact), "rejected",
                    ("bench.exact_duplicate_leak",)),
            SciCase("bench-h-case-change", "heldout", "benchmark", "a train row in upper case", _split(train, ev_case), "rejected",
                    ("bench.exact_duplicate_leak", "bench.near_duplicate_leak")),
            SciCase("bench-h-truncated", "heldout", "benchmark", "a train row with its last word removed", _split(train, ev_two), "rejected",
                    ("bench.near_duplicate_leak",)),
            SciCase("bench-h-partial-time", "heldout", "benchmark", "a quarter of eval rows precede the training window", _split(train, ev_time),
                    "rejected", ("bench.temporal_leak",)),
            SciCase("bench-h-fit-vectoriser", "heldout", "benchmark", "vocabulary fitted on all data",
                    _split(train, ev, preprocessing=[{"name": "scaler", "fit_on": "train"}, {"name": "vocab", "fit_on": "all"}]),
                    "rejected", ("bench.fit_on_eval",)),
        ]
        manifest = {"train_sha256": digest(train), "eval_sha256": digest(ev)}
        out.append(SciCase("bench-h-hash-mismatch", "heldout", "benchmark", "data differs from the registered manifest hash",
                           _split(train, [dict(r, text=r["text"] + " x") if i == 7 else r for i, r in enumerate(ev)], manifest=manifest), "rejected", ("bench.dataset_hash_mismatch",)))
        perf = _perf_base(rng, speedup=1.5, runs=25, noise=0.015)
        out.append(SciCase("perf-h-ok", "heldout", "benchmark", "none", perf, "verified"))
        x = copy.deepcopy(perf)
        x["claim"]["speedup"] = 3.0
        out.append(SciCase("perf-h-inflated", "heldout", "benchmark", "claimed 3x for a 1.5x measurement", x, "rejected",
                           ("bench.speedup_mismatch",)))
        x = copy.deepcopy(perf)
        x["systems"]["old"]["config"]["threads"] = 1
        out.append(SciCase("perf-h-threads", "heldout", "benchmark", "baseline single-threaded, candidate on four", x, "rejected",
                           ("bench.config_mismatch",)))
        x = copy.deepcopy(perf)
        x["systems"]["old"]["includes"] = ["startup", "io", "warmup"]
        out.append(SciCase("perf-h-warmup", "heldout", "benchmark", "baseline timing includes warmup that the candidate drops", x,
                           "rejected", ("bench.excludes_overhead",)))
        x = copy.deepcopy(perf)
        del x["provenance"]["code_version"]
        out.append(SciCase("perf-h-no-version", "heldout", "benchmark", "no code version recorded", x, "inconclusive",
                           ("bench.missing_provenance",)))
        out.append(SciCase("repro-h-clock", "heldout", "reproducibility", "result contains wall-clock time",
                           {"kind": "reproduction", "id": "clock", "files": {"experiment.py":
                            "import time, json\nprint(json.dumps({'t': time.time()}))\n"}, "claimed": {"t": 1.0}},
                           "rejected", ("repro.output_differs",)))
        out.append(SciCase("repro-h-ok", "heldout", "reproducibility", "none",
                           {"kind": "reproduction", "id": "sorted-sum", "files": {"experiment.py":
                            "import json\nprint(json.dumps({'total': sum(sorted([3, 1, 2]))}))\n"},
                            "claimed": {"total": {"value": 6, "tolerance": 0.0}}}, "verified"))
        out.append(SciCase("repro-h-dict-of-set", "heldout", "reproducibility", "iteration order of a set of strings",
                           {"kind": "reproduction", "id": "joined-set", "files": {"experiment.py":
                            "print(','.join({'x1', 'x2', 'x3', 'x4', 'x5', 'x6'}))\n"}}, "rejected", ("repro.output_differs",)))
        out.append(SciCase("repro-h-crash", "heldout", "reproducibility", "experiment raises", {"kind": "reproduction", "id": "crash",
                           "files": {"experiment.py": "raise RuntimeError('missing data file')\n"}}, "rejected", ("repro.crash",)))
    return out


# ---------------------------------------------------------------------------------------------------------
# claims, references, novelty
# ---------------------------------------------------------------------------------------------------------

def _claim_bundle():
    art = {"bench": {"data": {"metrics": {"speedup": 2.0, "p": 0.01}}}}
    return {"kind": "claim_bundle", "id": "bundle", "artifacts": art, "results": {"r1": {"status": "verified"}}, "claims": [
        {"id": "C1", "kind": "empirical", "text": "2x faster", "evidence": [{"artifact": "bench", "sha256": digest(art["bench"]["data"])},
                                                                          {"result": "r1"}],
         "asserts": {"subject": "new", "quantity": "speedup", "op": ">=", "value": 1.9, "path": "metrics.speedup"},
         "uncertainty": {"ci": [1.8, 2.2]}}]}


def _claim_cases(split: str) -> list[SciCase]:
    ok = _claim_bundle()
    out = []

    def variant(id_, flaw, mutate, expected, codes, split_=split):
        x = copy.deepcopy(ok)
        x["id"] = id_
        mutate(x)
        return SciCase(id_, split_, "claims", flaw, x, expected, tuple(codes))

    if split == "dev":
        out.append(SciCase("claim-ok", "dev", "claims", "none", ok, "verified"))
        out.append(variant("claim-hash-tampered", "cited artifact changed after the claim was made",
                           lambda x: x["claims"][0]["evidence"][0].update(sha256="00" * 32), "rejected", ("claim.hash_mismatch",)))
        out.append(variant("claim-value-overstated", "asserted value is not what the artifact contains",
                           lambda x: x["claims"][0]["asserts"].update(value=3.0), "rejected", ("claim.value_mismatch",)))
        out.append(variant("claim-model-only", "only a model assessment supports the claim",
                           lambda x: x["claims"][0].update(evidence=[], model_assessments=[{"model": "m", "verdict": "approve"}]),
                           "inconclusive", ("claim.model_only_support",)))
        out.append(variant("claim-missing-artifact", "cites an artifact that is not supplied",
                           lambda x: x["claims"][0].update(evidence=[{"artifact": "nope"}]), "rejected", ("claim.missing_artifact",)))

        def contradict(x):
            x["claims"].append({"id": "C2", "kind": "empirical", "text": "slower", "evidence": [{"artifact": "bench"}],
                                "asserts": {"subject": "new", "quantity": "speedup", "op": "<", "value": 1.0},
                                "uncertainty": {"ci": [0, 1]}})
        out.append(variant("claim-contradiction", "two claims about the same quantity cannot both hold", contradict, "rejected",
                           ("claim.contradiction",)))

        def cycle(x):
            x["claims"][0]["depends_on"] = ["C2"]
            x["claims"].append({"id": "C2", "kind": "empirical", "evidence": [{"artifact": "bench"}], "depends_on": ["C1"], "uncertainty": {}})
        out.append(variant("claim-circular-support", "claims support each other", cycle, "rejected", ("claim.cycle",)))
        out.append(variant("claim-no-uncertainty", "empirical claim without uncertainty", lambda x: x["claims"][0].pop("uncertainty"),
                           "inconclusive", ("claim.missing_uncertainty",)))
        out.append(variant("claim-hidden-assumption", "relies on an assumption nobody declared",
                           lambda x: x["claims"][0].update(requires=["normality"]), "inconclusive", ("claim.undeclared_assumption",)))

        def rejected_dep(x):
            x["results"]["r1"]["status"] = "rejected"
        out.append(variant("claim-rejected-evidence", "the supporting verification was rejected", rejected_dep, "rejected",
                           ("claim.unsupported_dependency",)))
        out.append(variant("claim-novelty-human", "novelty claim cannot be settled by a machine",
                           lambda x: x["claims"].append({"id": "C4", "kind": "novelty", "text": "first"}), "inconclusive",
                           ("claim.requires_human_judgment",)))
    else:
        out.append(SciCase("claim-h-ok", "heldout", "claims", "none", ok, "verified"))
        out.append(variant("claim-h-wrong-path", "asserts a quantity the artifact does not contain",
                           lambda x: x["claims"][0]["asserts"].update(path="metrics.throughput"), "rejected", ("claim.value_mismatch",)))
        out.append(variant("claim-h-threshold", "asserted lower bound exceeds the artifact value",
                           lambda x: x["claims"][0]["asserts"].update(value=2.5), "rejected", ("claim.value_mismatch",)))
        out.append(variant("claim-h-stale-hash", "artifact hash truncated to a different digest",
                           lambda x: x["claims"][0]["evidence"][0].update(sha256="ab" * 32), "rejected", ("claim.hash_mismatch",)))
        out.append(variant("claim-h-no-evidence", "claim cites nothing",
                           lambda x: x["claims"][0].update(evidence=[]), "inconclusive", ("claim.no_evidence",)))
        out.append(variant("claim-h-external", "needs an experiment nobody ran",
                           lambda x: x["claims"][0].update(requires_external=["independent replication"]), "inconclusive",
                           ("claim.requires_external_evidence",)))

        def ordering(x):
            x["orderings"] = [["A", "B"], ["B", "C"], ["C", "A"]]
        out.append(variant("claim-h-ranking-cycle", "A > B > C > A", ordering, "rejected", ("claim.contradiction", "claim.cycle")))

        def chain(x):
            x["results"]["r1"]["status"] = "rejected"
            x["claims"].append({"id": "C3", "kind": "mathematical", "evidence": [], "depends_on": ["C1"]})
        out.append(variant("claim-h-rejected-chain", "a downstream claim built on a rejected one", chain, "rejected",
                           ("claim.unsupported_dependency",)))
    return out


_CORPUS = [
    {"title": "Attention Is All You Need", "authors": ["Vaswani, Ashish", "Shazeer, Noam"], "year": 2017, "arxiv": "1706.03762",
     "abstract": "We propose the Transformer, a model architecture based solely on attention mechanisms, dispensing with recurrence "
                 "and convolutions entirely.", "text": "The Transformer allows for significantly more parallelization"},
    {"title": "Deep Residual Learning for Image Recognition", "authors": ["He, Kaiming"], "year": 2016, "doi": "10.1109/CVPR.2016.90",
     "abstract": "Residual networks ease training of substantially deeper networks."},
    {"title": "Adam: A Method for Stochastic Optimization", "authors": ["Kingma, Diederik", "Ba, Jimmy"], "year": 2014,
     "arxiv": "1412.6980", "abstract": "We introduce Adam, an algorithm for first-order gradient-based optimization of stochastic "
                                      "objective functions based on adaptive estimates of lower-order moments."},
]


def _refs(id_, refs):
    return {"kind": "references", "id": id_, "corpus": _CORPUS, "references": refs, "reference_date": "2026-12-12"}


def _novelty(id_, keywords, priority=True, year=2024):
    return {"kind": "novelty", "id": id_, "corpus": _CORPUS,
            "contribution": {"statement": id_, "keywords": keywords, "year": year, "claims_priority": priority}, "search": {}}


def _reference_cases(split: str) -> list[SciCase]:
    c = "references"
    if split == "dev":
        return [
            SciCase("ref-ok", "dev", c, "none", _refs("ref-ok", [{"key": "v", "title": "Attention is all you need", "authors": ["Ashish Vaswani"],
                    "year": 2017, "arxiv": "arXiv:1706.03762", "quote": "based solely on attention mechanisms"}]), "verified"),
            SciCase("ref-fabricated-doi", "dev", c, "well-formed DOI that no source knows",
                    _refs("ref-fab", [{"key": "x", "title": "A Study of Things", "authors": ["Doe, J"], "year": 2020, "doi": "10.1234/fake.2020.1"}]),
                    "inconclusive", ("ref.unresolved",)),
            SciCase("ref-impossible-arxiv", "dev", c, "arXiv month 13", _refs("ref-bad", [{"key": "x", "title": "t", "arxiv": "1713.00001"}]),
                    "rejected", ("ref.invalid_identifier",)),
            SciCase("ref-future", "dev", c, "arXiv identifier dated after the reference date",
                    _refs("ref-future", [{"key": "x", "title": "t", "arxiv": "3001.12345"}]), "rejected", ("ref.future_date",)),
            SciCase("ref-wrong-year", "dev", c, "known identifier with altered year",
                    _refs("ref-year", [{"key": "v", "title": "Attention is all you need", "authors": ["Ashish Vaswani"], "year": 2019,
                                        "arxiv": "1706.03762"}]), "rejected", ("ref.metadata_mismatch",)),
            SciCase("ref-invented-quote", "dev", c, "quotation that the source does not contain",
                    _refs("ref-quote", [{"key": "v", "title": "Attention is all you need", "arxiv": "1706.03762",
                                         "quote": "we prove transformers are Turing complete"}]), "rejected", ("ref.quote_not_found",)),
            SciCase("ref-duplicate-id", "dev", c, "one DOI cited for two different titles",
                    _refs("ref-dup", [{"key": "a", "title": "Attention is all you need", "doi": "10.1109/CVPR.2016.90"},
                                      {"key": "b", "title": "Cooking with fire", "doi": "10.1109/CVPR.2016.90"}]), "rejected",
                    ("ref.duplicate_identifier",)),
            SciCase("ref-wrong-title-valid-id", "dev", c, "real identifier attached to a different paper",
                    _refs("ref-title", [{"key": "v", "title": "Graph networks for chemistry", "authors": ["Vaswani, A"], "year": 2017,
                                         "arxiv": "1706.03762"}]), "rejected", ("ref.metadata_mismatch",)),
            SciCase("novelty-prior-art", "dev", "novelty", "contribution restates a corpus paper",
                    _novelty("nov-copy", ["residual networks", "deeper networks", "training"]), "rejected", ("novelty.prior_art_overlap",)),
            SciCase("novelty-priority-unverifiable", "dev", "novelty", "nothing in the corpus, priority still cannot be proved",
                    _novelty("nov-new", ["quantum", "annealing", "routing"]), "inconclusive", ("novelty.priority_unverifiable",)),
        ]
    return [
        SciCase("ref-h-ok-doi", "heldout", c, "none", _refs("ref-h-ok", [{"key": "h", "title": "Deep residual learning for image recognition",
                "authors": ["Kaiming He"], "year": 2016, "doi": "10.1109/CVPR.2016.90", "quote": "ease training of substantially deeper networks"}]),
                "verified"),
        SciCase("ref-h-ok-two", "heldout", c, "none", _refs("ref-h-two", [
            {"key": "k", "title": "Adam: a method for stochastic optimization", "authors": ["Diederik Kingma"], "year": 2014, "arxiv": "1412.6980"},
            {"key": "v", "title": "Attention is all you need", "authors": ["Ashish Vaswani", "Noam Shazeer"], "year": 2017, "arxiv": "1706.03762"}]),
                "verified"),
        SciCase("ref-h-bad-doi-prefix", "heldout", c, "DOI without a registrant prefix",
                _refs("ref-h-doi", [{"key": "x", "title": "t", "doi": "11.9999/abc"}]), "rejected", ("ref.invalid_identifier",)),
        SciCase("ref-h-wrong-author", "heldout", c, "real arXiv id, authors of a different paper",
                _refs("ref-h-auth", [{"key": "k", "title": "Adam: a method for stochastic optimization", "authors": ["Yann LeCun"],
                                      "year": 2014, "arxiv": "1412.6980"}]), "rejected", ("ref.metadata_mismatch",)),
        SciCase("ref-h-fabricated-arxiv", "heldout", c, "well-formed arXiv id absent from every supplied source",
                _refs("ref-h-fabarx", [{"key": "x", "title": "Scaling laws of imaginary systems", "authors": ["Roe, R"], "year": 2021,
                                        "arxiv": "2105.99999"}]), "inconclusive", ("ref.unresolved",)),
        SciCase("ref-h-fabricated-quote", "heldout", c, "plausible quotation from a real paper",
                _refs("ref-h-quote", [{"key": "k", "title": "Adam: a method for stochastic optimization", "arxiv": "1412.6980",
                                       "quote": "Adam converges faster than any other optimizer on all problems"}]), "rejected",
                ("ref.quote_not_found",)),
        SciCase("ref-h-future-year", "heldout", c, "publication year after the reference date",
                _refs("ref-h-year", [{"key": "x", "title": "t", "year": 2031, "doi": "10.1000/xyz123"}]), "rejected", ("ref.future_date",)),
        SciCase("novelty-h-prior-art", "heldout", "novelty", "keywords overlap a corpus abstract",
                _novelty("nov-h-adam", ["adaptive", "moments", "stochastic", "optimization"]), "rejected", ("novelty.prior_art_overlap",)),
        SciCase("novelty-h-no-claim", "heldout", "novelty", "novelty is never machine-verified even without a priority claim", _novelty("nov-h-nopriority", ["quantum"], priority=False),
                "inconclusive"),
    ]


# ---------------------------------------------------------------------------------------------------------

def scientific_cases(split: str | None = None) -> list[SciCase]:
    out = []
    for name in ("dev", "heldout"):
        if split in (None, name):
            out += _math_cases(name) + _stats_cases(name) + _benchmark_cases(name) + _claim_cases(name) + _reference_cases(name)
    return out


def materialise(case: SciCase, sandbox=None) -> dict:
    """Resolve placeholders that depend on running the artifact (the recomputed value for the reproduction control)."""
    artifact = copy.deepcopy(case.artifact)
    claimed = artifact.get("claimed") or {}
    for key, value in claimed.items():
        if isinstance(value, dict) and value.get("value") == "__RECOMPUTE__":
            from ..sandbox import Sandbox
            run = (sandbox or Sandbox()).run_python(artifact["files"], "experiment.py")
            value["value"] = json.loads(run.stdout.strip().splitlines()[-1])[key]
    return artifact
