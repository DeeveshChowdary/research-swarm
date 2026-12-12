"""Statistical-validity contract: recompute the claimed inference from raw data and check its logic.

Artifact (`kind: "statistical_claim"`):

    {"id", "claim": {"type": "difference" | "no_effect", "direction": "a_greater" | "b_greater" | "differs",
                     "alpha": 0.05, "equivalence_margin": optional, "min_effect": optional},
     "groups": {"a": [..], "b": [..]},               # raw observations (preferred)
     "clusters": {"a": [..], "b": [..]},              # optional unit id per observation
     "cluster_adjusted": false,                       # true if the analysis accounts for clustering
     "tests_run": 1, "multiple_testing_correction": "none" | "bonferroni" | "holm" | "fdr",
     "reported": {"mean_a", "mean_b", "n_a", "n_b", "sd_a", "sd_b", "p_value", "ci": [lo, hi]}}

Everything is recomputed with the standard library: Welch's t-test through the regularised incomplete
beta function, cross-checked against a seeded permutation test. The check never trusts a reported
number it can recompute, and an empirical claim without an uncertainty estimate is never verified.
"""

from __future__ import annotations

import math
import random
import statistics

from .contracts import ASSURANCE_RECOMPUTED, ResultBuilder

MIN_N = 10
POWER_TARGET = 0.8
SEED = 20240607


# ---- distributions -----------------------------------------------------------------------------

def _betacf(a: float, b: float, x: float) -> float:
    tiny = 1e-300
    qab, qap, qam = a + b, a + 1.0, a - 1.0
    c, d = 1.0, 1.0 - qab * x / qap
    d = 1.0 / (d if abs(d) > tiny else tiny)
    h = d
    for m in range(1, 400):
        m2 = 2 * m
        aa = m * (b - m) * x / ((qam + m2) * (a + m2))
        d = 1.0 + aa * d
        d = 1.0 / (d if abs(d) > tiny else tiny)
        c = 1.0 + aa / c
        c = c if abs(c) > tiny else tiny
        h *= d * c
        aa = -(a + m) * (qab + m) * x / ((a + m2) * (qap + m2))
        d = 1.0 + aa * d
        d = 1.0 / (d if abs(d) > tiny else tiny)
        c = 1.0 + aa / c
        c = c if abs(c) > tiny else tiny
        delta = d * c
        h *= delta
        if abs(delta - 1.0) < 1e-14:
            break
    return h


def betainc(a: float, b: float, x: float) -> float:
    """Regularised incomplete beta function I_x(a, b)."""
    if x <= 0.0:
        return 0.0
    if x >= 1.0:
        return 1.0
    front = math.exp(math.lgamma(a + b) - math.lgamma(a) - math.lgamma(b) + a * math.log(x) + b * math.log1p(-x))
    if x < (a + 1.0) / (a + b + 2.0):
        return front * _betacf(a, b, x) / a
    return 1.0 - front * _betacf(b, a, 1.0 - x) / b


def t_cdf(t: float, df: float) -> float:
    tail = 0.5 * betainc(df / 2.0, 0.5, df / (df + t * t))
    return 1.0 - tail if t > 0 else tail


def t_two_sided_p(t: float, df: float) -> float:
    return betainc(df / 2.0, 0.5, df / (df + t * t))


def t_quantile(probability: float, df: float) -> float:
    """Inverse CDF by bisection; accurate far beyond what interval checks need."""
    lo, hi = -1e3, 1e3
    for _ in range(200):
        mid = (lo + hi) / 2
        if t_cdf(mid, df) < probability:
            lo = mid
        else:
            hi = mid
    return (lo + hi) / 2


def normal_cdf(x: float) -> float:
    return 0.5 * math.erfc(-x / math.sqrt(2.0))


def normal_quantile(p: float) -> float:
    lo, hi = -10.0, 10.0
    for _ in range(100):
        mid = (lo + hi) / 2
        if normal_cdf(mid) < p:
            lo = mid
        else:
            hi = mid
    return (lo + hi) / 2


# ---- tests --------------------------------------------------------------------------------------

def welch(a: list[float], b: list[float]) -> dict:
    na, nb = len(a), len(b)
    ma, mb = statistics.fmean(a), statistics.fmean(b)
    va, vb = statistics.variance(a), statistics.variance(b)
    se2 = va / na + vb / nb
    if se2 == 0:
        same = ma == mb
        return {"diff": ma - mb, "se": 0.0, "t": 0.0 if same else math.inf, "df": na + nb - 2,
                "p": 1.0 if same else 0.0, "means": (ma, mb), "sds": (math.sqrt(va), math.sqrt(vb))}
    se = math.sqrt(se2)
    t = (ma - mb) / se
    df = se2 ** 2 / ((va / na) ** 2 / (na - 1) + (vb / nb) ** 2 / (nb - 1))
    return {"diff": ma - mb, "se": se, "t": t, "df": df, "p": t_two_sided_p(t, df),
            "means": (ma, mb), "sds": (math.sqrt(va), math.sqrt(vb))}


def welch_interval(result: dict, level: float = 0.95) -> tuple[float, float]:
    half = t_quantile(0.5 + level / 2, result["df"]) * result["se"]
    return result["diff"] - half, result["diff"] + half


def permutation_p(a: list[float], b: list[float], rounds: int = 4000) -> float:
    rng = random.Random(SEED)
    pooled = list(a) + list(b)
    na = len(a)
    observed = abs(statistics.fmean(a) - statistics.fmean(b))
    hits = 1
    for _ in range(rounds):
        rng.shuffle(pooled)
        if abs(statistics.fmean(pooled[:na]) - statistics.fmean(pooled[na:])) >= observed - 1e-12:
            hits += 1
    return hits / (rounds + 1)


def power_for(effect: float, se: float, alpha: float) -> float:
    """Two-sided normal-approximation power at a given true difference. An approximation, labelled as such."""
    if se <= 0:
        return 1.0
    z = normal_quantile(1 - alpha / 2)
    shift = abs(effect) / se
    return normal_cdf(shift - z) + normal_cdf(-shift - z)


def adjusted_threshold(correction: str, alpha: float, tests: int) -> float:
    return alpha / tests if correction in ("bonferroni", "holm") and tests > 1 else alpha


# ---- helpers ------------------------------------------------------------------------------------

def _close(reported, computed, rel=0.01, absolute=1e-9) -> bool:
    return abs(reported - computed) <= max(absolute, rel * abs(computed))


def _p_consistent(reported: float, computed: float) -> bool:
    if abs(reported - computed) <= 0.005:
        return True
    if reported <= 0 or computed <= 0:
        return False
    return abs(math.log10(reported) - math.log10(computed)) <= 0.15


def _floats(values) -> list[float]:
    return [float(value) for value in values]


def check_statistics(artifact: dict) -> dict:
    builder = ResultBuilder("statistical_validity", artifact.get("id", "statistical_claim"))
    claim = artifact.get("claim", {})
    alpha = float(claim.get("alpha", 0.05))
    kind = claim.get("type", "difference")
    direction = claim.get("direction", "differs")
    reported = artifact.get("reported", {})
    groups = artifact.get("groups")
    builder.quality = {"deterministic_validators": True, "hash_pinned_inputs": groups is not None,
                       "raw_data_available": groups is not None, "uncertainty_quantified": False}
    builder.reproducibility = {"status": "deterministic", "runs": 1, "seed": SEED,
                               "note": "Closed-form recomputation plus a seeded permutation cross-check."}

    has_interval = bool(reported.get("ci")) or all(k in reported for k in ("sd_a", "sd_b", "n_a", "n_b"))
    builder.quality["uncertainty_quantified"] = has_interval
    if not has_interval:
        builder.add("stats.missing_uncertainty",
                    "The claim reports no confidence interval, or standard deviations with sample sizes")

    if groups is None:
        builder.notes.append("No raw data supplied: the inference cannot be recomputed, only checked for internal consistency.")
        _summary_only_checks(builder, reported, alpha, claim)
        return builder.build()

    a, b = _floats(groups["a"]), _floats(groups["b"])
    if min(len(a), len(b)) < 2:
        builder.add("stats.small_sample", "Each group needs at least two observations to estimate variance", n_a=len(a), n_b=len(b))
        return builder.build()
    result = welch(a, b)
    interval = welch_interval(result, 1 - alpha)
    builder.metrics = {"n_a": len(a), "n_b": len(b), "mean_a": result["means"][0], "mean_b": result["means"][1],
                       "difference": result["diff"], "t": result["t"], "df": result["df"], "p_value": result["p"],
                       "interval_level": 1 - alpha, "interval": list(interval)}

    # Independent cross-check of the analytic p-value.
    perm = permutation_p(a, b)
    builder.metrics["permutation_p"] = perm
    agree = abs(perm - result["p"]) <= max(0.03, 0.5 * result["p"])
    builder.metrics["methods_agree"] = agree
    builder.quality["independently_reproduced"] = agree
    if not agree:
        builder.notes.append(f"Welch p={result['p']:.4g} and permutation p={perm:.4g} disagree; "
                             "distributional assumptions may be violated or the sample is tiny.")

    # Reported summaries versus raw data.
    for key, value in (("mean_a", result["means"][0]), ("mean_b", result["means"][1]),
                       ("sd_a", result["sds"][0]), ("sd_b", result["sds"][1]), ("n_a", len(a)), ("n_b", len(b))):
        if key in reported:
            ok = _close(float(reported[key]), value, rel=0.01, absolute=0.005)
            builder.test(f"summary:{key}", "recomputation", ok, expected=value, observed=reported[key])
            if not ok:
                builder.add("stats.summary_mismatch", f"Reported {key}={reported[key]} but the raw data give {value:.6g}",
                            subject=key, reported=reported[key], computed=value)
                builder.counterexample("stats.summary_mismatch", {"statistic": key}, value, reported[key],
                                       f"{key} recomputed from raw data", "recomputation")

    n_min = min(len(a), len(b))
    if n_min < int(claim.get("min_n", MIN_N)):
        builder.add("stats.small_sample", f"Smallest group has {n_min} observations (minimum {claim.get('min_n', MIN_N)})",
                    n_min=n_min)

    # Pseudoreplication: dependent measurements treated as independent.
    clusters = artifact.get("clusters")
    if clusters and not artifact.get("cluster_adjusted", False):
        units = {side: len(set(map(str, clusters[side]))) for side in ("a", "b") if side in clusters}
        observations = {"a": len(a), "b": len(b)}
        repeated = {side: (observations[side], units[side]) for side in units if units[side] < observations[side]}
        builder.test("independence", "design", not repeated, observed=repeated)
        if repeated:
            builder.add("stats.pseudoreplication",
                        "Observations share experimental units but are analysed as independent samples",
                        observations_vs_units=repeated)
            builder.counterexample("stats.pseudoreplication", {"group": next(iter(repeated))},
                                   "independent units", repeated, "Fewer units than observations", "design_check")
            return _finish(builder, claim, result, alpha)
    elif clusters:
        builder.test("independence", "design", True, note="analysis declares cluster adjustment")

    p = result["p"]
    # Reported p-value.
    if "p_value" in reported:
        ok = _p_consistent(float(reported["p_value"]), p)
        builder.test("p_value", "recomputation", ok, expected=p, observed=reported["p_value"])
        if not ok:
            builder.add("stats.p_value_mismatch", f"Reported p={reported['p_value']} but recomputation gives p={p:.4g}",
                        reported=reported["p_value"], computed=p)
            builder.counterexample("stats.p_value_mismatch", {"test": "welch_t"}, p, reported["p_value"],
                                   "p-value recomputed from raw data", "recomputation")

    # Reported interval versus computed and versus the stated conclusion.
    if reported.get("ci"):
        lo, hi = map(float, reported["ci"])
        ok = _close(lo, interval[0], rel=0.05, absolute=0.02 * max(result["se"], 1e-9)) and \
            _close(hi, interval[1], rel=0.05, absolute=0.02 * max(result["se"], 1e-9))
        builder.test("interval", "recomputation", ok, expected=list(interval), observed=[lo, hi])
        if not ok:
            builder.add("stats.summary_mismatch", f"Reported interval [{lo:.4g}, {hi:.4g}] differs from the recomputed "
                        f"[{interval[0]:.4g}, {interval[1]:.4g}]", subject="ci")
        if kind == "difference" and lo <= 0 <= hi:
            builder.add("stats.ci_contradicts_claim", "The reported interval contains zero but a difference is claimed",
                        interval=[lo, hi])
            builder.test("interval_vs_claim", "logic", False)

    return _finish(builder, claim, result, alpha)


def _finish(builder: ResultBuilder, claim: dict, result: dict, alpha: float) -> dict:
    kind = claim.get("type", "difference")
    direction = claim.get("direction", "differs")
    artifact_tests = int(claim.get("tests_run", 1))
    correction = claim.get("multiple_testing_correction", "none")
    p = result["p"]
    se = result["se"]
    if kind == "difference":
        direction_ok = (direction == "differs" or (direction == "a_greater" and result["diff"] > 0)
                        or (direction == "b_greater" and result["diff"] < 0))
        builder.test("direction", "logic", direction_ok, expected=direction, observed=result["diff"])
        if not direction_ok:
            builder.add("stats.not_significant", f"The data show a difference of {result['diff']:.4g}, "
                        f"opposite to the claimed direction {direction}", subject="direction")
        elif p > alpha:
            builder.test("significance", "recomputation", False, expected=f"p<={alpha}", observed=p)
            builder.add("stats.not_significant", f"Recomputed p={p:.4g} exceeds alpha={alpha}", p=p, alpha=alpha)
            builder.counterexample("stats.not_significant", {"alpha": alpha}, f"p<={alpha}", p,
                                   "Claimed significance not reproduced", "recomputation")
        else:
            threshold = adjusted_threshold(correction, alpha, artifact_tests)
            if artifact_tests > 1 and correction == "none":
                bonferroni = alpha / artifact_tests
                if p > bonferroni:
                    builder.test("multiple_comparisons", "logic", False, expected=f"p<={bonferroni:.4g}", observed=p)
                    builder.add("stats.multiple_comparisons",
                                f"p={p:.4g} is significant at {alpha} only because {artifact_tests} comparisons were run "
                                f"uncorrected (Bonferroni threshold {bonferroni:.4g})", tests=artifact_tests)
                    builder.counterexample("stats.multiple_comparisons", {"tests": artifact_tests}, f"p<={bonferroni:.4g}",
                                           p, "Fails the family-wise correction", "recomputation")
                else:
                    builder.test("multiple_comparisons", "logic", True)
            elif correction in ("bonferroni", "holm") and artifact_tests > 1:
                ok = p <= threshold
                builder.test("multiple_comparisons", "logic", ok, expected=f"p<={threshold:.4g}", observed=p)
                if not ok:
                    builder.add("stats.multiple_comparisons", f"p={p:.4g} exceeds the corrected threshold {threshold:.4g}")
            else:
                builder.test("significance", "recomputation", True, observed=p)
            min_effect = claim.get("min_effect")
            if min_effect is not None:
                power = power_for(float(min_effect), se, alpha)
                builder.metrics["power_at_min_effect"] = power
                if power < 0.5:
                    builder.add("stats.underpowered", f"Power to detect the smallest relevant effect is {power:.2f}; "
                                "significant results from such studies overestimate effects", power=power)
    elif kind == "no_effect":
        margin = claim.get("equivalence_margin")
        lo, hi = welch_interval(result, 1 - 2 * alpha)  # TOST uses a 1-2*alpha interval
        builder.metrics["equivalence_interval"] = [lo, hi]
        if margin is not None and -float(margin) <= lo and hi <= float(margin):
            builder.test("equivalence", "recomputation", True, observed=[lo, hi], expected=f"within +-{margin}")
        else:
            min_effect = claim.get("min_effect", margin)
            power = power_for(float(min_effect), se, alpha) if min_effect is not None else None
            builder.metrics["power_at_min_effect"] = power
            builder.test("equivalence", "recomputation", False, observed=[lo, hi],
                         expected=f"within +-{margin}" if margin is not None else "an equivalence margin")
            why = ("no equivalence margin was declared" if margin is None else
                   f"the equivalence interval [{lo:.3g}, {hi:.3g}] is not inside +-{margin}")
            suffix = f" (power {power:.2f} at the smallest relevant effect)" if power is not None else ""
            builder.add("stats.absence_of_evidence",
                        f"A non-significant difference (p={p:.3g}) is reported as no effect, but {why}{suffix}", p=p)
            builder.counterexample("stats.absence_of_evidence", {"margin": margin}, "interval inside the margin",
                                   [lo, hi], "Equivalence not demonstrated", "recomputation")
    builder.assurance = ASSURANCE_RECOMPUTED
    return builder.build()


def _summary_only_checks(builder: ResultBuilder, reported: dict, alpha: float, claim: dict) -> None:
    """Without raw data, only internal consistency of the reported summary can be checked."""
    needed = ("mean_a", "mean_b", "sd_a", "sd_b", "n_a", "n_b")
    if all(key in reported for key in needed):
        na, nb = int(reported["n_a"]), int(reported["n_b"])
        va, vb = float(reported["sd_a"]) ** 2, float(reported["sd_b"]) ** 2
        se2 = va / na + vb / nb
        if se2 > 0 and na > 1 and nb > 1:
            t = (float(reported["mean_a"]) - float(reported["mean_b"])) / math.sqrt(se2)
            df = se2 ** 2 / ((va / na) ** 2 / (na - 1) + (vb / nb) ** 2 / (nb - 1))
            p = t_two_sided_p(t, df)
            builder.metrics = {"p_value_from_summary": p, "df": df}
            if "p_value" in reported:
                ok = _p_consistent(float(reported["p_value"]), p)
                builder.test("p_value_from_summary", "recomputation", ok, expected=p, observed=reported["p_value"])
                if not ok:
                    builder.add("stats.p_value_mismatch", f"Reported p={reported['p_value']} but the summary statistics "
                                f"imply p={p:.4g}")
            if min(na, nb) < int(claim.get("min_n", MIN_N)):
                builder.add("stats.small_sample", f"Smallest group has {min(na, nb)} observations")
    else:
        builder.add("stats.missing_uncertainty", "Summary statistics are incomplete: means, standard deviations and sample "
                    "sizes are all required to recompute the inference")
    builder.notes.append("Inconclusive by design: summaries cannot be recomputed without raw data, so this is at most internally consistent.")


verify_statistics = check_statistics
