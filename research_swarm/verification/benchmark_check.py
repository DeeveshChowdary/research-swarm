"""Benchmark-integrity and experimental-reproducibility contracts.

Three artifact kinds, all checked by deterministic code:

* `dataset_split`: train/eval leakage (exact and near duplicates, shared groups, temporal overlap,
  preprocessing fitted on evaluation data, features that determine the label, dataset hash drift).
* `benchmark_claim`: a performance comparison (provenance, identical configuration, identical statistic,
  recomputed speedup, repetition count, variance, overhead accounting).
* `reproduction`: an experiment re-executed in two fresh sandboxes with different hash seeds; the
  output must be identical and must contain the claimed numbers.
"""

from __future__ import annotations

import json
import math
import random
import re
import statistics
from collections import Counter, defaultdict

from ..model import canonical, digest
from .contracts import ASSURANCE_NONE, ASSURANCE_RECOMPUTED, ASSURANCE_TESTED, ResultBuilder
from .sandbox import Sandbox
from .stats_check import SEED, welch

NEAR_DUPLICATE_THRESHOLD = 0.8
MIN_RUNS = 5
MAX_REPORTED = 5


# ---- dataset splits -----------------------------------------------------------------------------

def _record_key(record, ignore: set[str]) -> str:
    if isinstance(record, dict):
        return canonical({k: v for k, v in record.items() if k not in ignore})
    return canonical(record)


def _text_of(record, ignore: set[str], text_field: str | None) -> str:
    if isinstance(record, dict):
        if text_field and text_field in record:
            return str(record[text_field])
        return " ".join(str(v) for k, v in sorted(record.items()) if k not in ignore)
    return str(record)


def _shingles(text: str, size: int = 3) -> frozenset:
    words = re.findall(r"\w+", text.lower())
    if len(words) <= size:
        return frozenset([tuple(words)]) if words else frozenset()
    return frozenset(tuple(words[i:i + size]) for i in range(len(words) - size + 1))


def _jaccard(a: frozenset, b: frozenset) -> float:
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


def _near_duplicates(train_texts: list[str], eval_texts: list[str], threshold: float) -> list[tuple[int, int, float]]:
    """Inverted index over shingles keeps this near-linear on realistic data."""
    train_sets = [_shingles(t) for t in train_texts]
    index: dict[tuple, list[int]] = defaultdict(list)
    for position, shingle_set in enumerate(train_sets):
        for shingle in shingle_set:
            index[shingle].append(position)
    found = []
    for e_pos, text in enumerate(eval_texts):
        e_set = _shingles(text)
        candidates = Counter()
        for shingle in e_set:
            for t_pos in index.get(shingle, ()):
                candidates[t_pos] += 1
        best = max(((_jaccard(e_set, train_sets[t_pos]), t_pos) for t_pos in candidates), default=(0.0, -1))
        if best[0] >= threshold:
            found.append((best[1], e_pos, best[0]))
    return found


def check_split(artifact: dict) -> dict:
    builder = ResultBuilder("benchmark_integrity", artifact.get("id", "dataset_split"))
    builder.quality = {"deterministic_validators": True, "hash_pinned_inputs": "manifest" in artifact,
                       "raw_data_available": True}
    builder.reproducibility = {"status": "deterministic", "runs": 1, "note": "Pure set computation over the supplied records."}
    train, evaluation = artifact["train"], artifact["eval"]
    ignore = set(artifact.get("ignore_fields", [])) | {artifact.get("id_field", "id")}
    builder.metrics = {"train_records": len(train), "eval_records": len(evaluation)}

    manifest = artifact.get("manifest", {})
    for side, data in (("train", train), ("eval", evaluation)):
        expected = manifest.get(f"{side}_sha256")
        if expected:
            actual = digest(data)
            builder.test(f"hash:{side}", "provenance", actual == expected, expected=expected, observed=actual)
            if actual != expected:
                builder.add("bench.dataset_hash_mismatch", f"The {side} data hashes to {actual[:12]} but the manifest says {expected[:12]}",
                            subject=side)

    train_keys = {_record_key(r, ignore): i for i, r in enumerate(train)}
    exact = [(train_keys[key], j) for j, r in enumerate(evaluation) if (key := _record_key(r, ignore)) in train_keys]
    builder.metrics["exact_duplicates"] = len(exact)
    builder.test("exact_duplicates", "leakage", not exact, observed=len(exact))
    if exact:
        builder.add("bench.exact_duplicate_leak", f"{len(exact)} evaluation records also appear in the training data",
                    examples=[{"train_index": t, "eval_index": e} for t, e in exact[:MAX_REPORTED]])
        t, e = exact[0]
        builder.counterexample("bench.exact_duplicate_leak", {"train_index": t, "eval_index": e}, "disjoint records",
                               evaluation[e], "Evaluation record duplicated in training data", "set_intersection")

    text_field = artifact.get("text_field")
    near = _near_duplicates([_text_of(r, ignore, text_field) for r in train], [_text_of(r, ignore, text_field) for r in evaluation],
                            float(artifact.get("near_duplicate_threshold", NEAR_DUPLICATE_THRESHOLD)))
    exact_eval = {e for _, e in exact}
    near = [item for item in near if item[1] not in exact_eval]
    builder.metrics["near_duplicates"] = len(near)
    builder.test("near_duplicates", "leakage", not near, observed=len(near))
    if near:
        t, e, score = near[0]
        builder.add("bench.near_duplicate_leak", f"{len(near)} evaluation records are near-copies of training records (Jaccard >= "
                    f"{artifact.get('near_duplicate_threshold', NEAR_DUPLICATE_THRESHOLD)})",
                    examples=[{"train_index": a, "eval_index": b, "similarity": round(s, 3)} for a, b, s in near[:MAX_REPORTED]])
        builder.counterexample("bench.near_duplicate_leak", {"train_index": t, "eval_index": e}, "dissimilar records",
                               {"similarity": round(score, 3), "eval": evaluation[e]}, "Near-duplicate across the split", "shingle_jaccard")

    group_field = artifact.get("group_field")
    if group_field:
        train_groups = {r[group_field] for r in train if isinstance(r, dict) and group_field in r}
        eval_groups = {r[group_field] for r in evaluation if isinstance(r, dict) and group_field in r}
        shared = sorted(train_groups & eval_groups, key=str)
        builder.test("group_overlap", "leakage", not shared, observed=len(shared))
        if shared:
            builder.add("bench.group_leak", f"{len(shared)} {group_field} values appear on both sides of the split",
                        examples=shared[:MAX_REPORTED])
            builder.counterexample("bench.group_leak", {"group_field": group_field}, "disjoint groups", shared[:MAX_REPORTED],
                                   "Entity present in both train and eval", "set_intersection")

    time_field = artifact.get("time_field")
    if time_field and artifact.get("temporal", True):
        train_times = [r[time_field] for r in train if isinstance(r, dict) and time_field in r]
        eval_times = [r[time_field] for r in evaluation if isinstance(r, dict) and time_field in r]
        if train_times and eval_times:
            latest_train, earliest_eval = max(train_times), min(eval_times)
            ok = latest_train <= earliest_eval
            builder.test("temporal_order", "leakage", ok, expected=f"train <= eval", observed=[latest_train, earliest_eval])
            if not ok:
                leaking = sum(1 for t in eval_times if t < latest_train)
                builder.add("bench.temporal_leak", f"Training data extends to {latest_train} but evaluation starts at {earliest_eval} "
                            f"({leaking} evaluation records precede the newest training record)")
                builder.counterexample("bench.temporal_leak", {"time_field": time_field}, "latest train <= earliest eval",
                                       {"latest_train": latest_train, "earliest_eval": earliest_eval},
                                       "Evaluation overlaps training in time", "time_ordering")

    for step in artifact.get("preprocessing", []):
        fitted = step.get("fit_on", "train")
        ok = fitted == "train"
        builder.test(f"fit:{step.get('name', '?')}", "leakage", ok, observed=fitted)
        if not ok:
            builder.add("bench.fit_on_eval", f"Preprocessing step {step.get('name', '?')!r} was fitted on {fitted!r} data",
                        subject=step.get("name"))
            builder.counterexample("bench.fit_on_eval", {"step": step.get("name")}, "fit_on = train", fitted,
                                   "Statistics estimated on evaluation data", "declared_pipeline")

    label_field = artifact.get("label_field")
    if label_field:
        _label_leak(builder, artifact, train, evaluation, label_field, ignore)

    builder.assurance = ASSURANCE_RECOMPUTED
    return builder.build()


def _label_leak(builder: ResultBuilder, artifact: dict, train: list, evaluation: list, label_field: str, ignore: set[str]) -> None:
    """A feature whose values nearly determine the label, but which is not one-per-row, is suspicious."""
    allowed = set(artifact.get("allowed_features", []))
    rows = [r for r in train + evaluation if isinstance(r, dict) and label_field in r]
    if len(rows) < 20:
        return
    purity_floor = float(artifact.get("label_leak_purity", 0.98))
    features = {key for r in rows for key in r} - {label_field} - ignore - allowed
    flagged = []
    for feature in sorted(features):
        by_value: dict[str, Counter] = defaultdict(Counter)
        for r in rows:
            if feature in r:
                by_value[canonical(r[feature])][canonical(r[label_field])] += 1
        covered = sum(sum(c.values()) for c in by_value.values())
        if covered < 0.9 * len(rows) or len(by_value) > 0.5 * covered:
            continue
        purity = sum(max(c.values()) for c in by_value.values()) / covered
        base = max(Counter(canonical(r[label_field]) for r in rows).values()) / len(rows)
        if purity >= purity_floor and purity - base >= 0.2:
            flagged.append((feature, purity))
    builder.test("label_leak", "leakage", not flagged, observed=[(f, round(p, 3)) for f, p in flagged])
    if flagged:
        feature, purity = flagged[0]
        builder.add("bench.label_leak", f"Feature {feature!r} predicts {label_field!r} with {purity:.1%} purity; "
                    "declare it in allowed_features if it is legitimately available at prediction time",
                    features=[f for f, _ in flagged])
        builder.counterexample("bench.label_leak", {"feature": feature}, "no single feature determines the label",
                               round(purity, 4), "Near-deterministic feature-to-label mapping", "purity_scan")


# ---- performance claims ---------------------------------------------------------------------------

PROVENANCE_REQUIRED = ("command", "environment", "code_version", "dataset_sha256")
STATISTICS = {
    "mean": statistics.fmean, "median": statistics.median, "min": min, "max": max,
}


def _bootstrap_ratio(base: list[float], cand: list[float], statistic: str, rounds: int = 2000) -> tuple[float, float]:
    rng = random.Random(SEED)
    fn = STATISTICS[statistic]
    ratios = []
    for _ in range(rounds):
        b = fn([rng.choice(base) for _ in base])
        c = fn([rng.choice(cand) for _ in cand])
        if c > 0:
            ratios.append(b / c)
    ratios.sort()
    return ratios[int(0.025 * len(ratios))], ratios[int(0.975 * len(ratios)) - 1]


def check_benchmark(artifact: dict) -> dict:
    builder = ResultBuilder("benchmark_integrity", artifact.get("id", "benchmark_claim"))
    claim = artifact["claim"]
    systems = artifact["systems"]
    base_name, cand_name = claim["baseline"], claim["candidate"]
    base, cand = systems[base_name], systems[cand_name]
    statistic = claim.get("statistic", "mean")
    builder.quality = {"deterministic_validators": True, "hash_pinned_inputs": bool(artifact.get("provenance", {}).get("dataset_sha256")),
                       "raw_data_available": True, "uncertainty_quantified": True}
    builder.reproducibility = {"status": "recomputed_from_samples", "runs": 1, "seed": SEED,
                               "note": "Statistics recomputed from raw measurements; bootstrap seeded."}

    provenance = artifact.get("provenance", {})
    missing = [key for key in PROVENANCE_REQUIRED if not provenance.get(key)]
    if missing:
        builder.add("bench.missing_provenance", f"Measurement provenance is missing: {', '.join(missing)}", missing=missing)
    builder.quality["hash_pinned_inputs"] = not missing

    if artifact.get("stochastic") and provenance.get("seed") is None:
        builder.add("bench.unseeded", "The benchmark is stochastic but declares no random seed")

    # Identical workload and settings.
    differing = sorted(k for k in set(base.get("config", {})) | set(cand.get("config", {}))
                       if base.get("config", {}).get(k) != cand.get("config", {}).get(k))
    builder.test("identical_config", "benchmark_design", not differing, observed=differing)
    if differing:
        details = {k: [base.get("config", {}).get(k), cand.get("config", {}).get(k)] for k in differing}
        builder.add("bench.config_mismatch", f"The compared systems ran with different settings: {', '.join(differing)}", differences=details)
        builder.counterexample("bench.config_mismatch", {"settings": differing}, "identical", details,
                               "Unequal workload or configuration", "config_diff")

    # Same summary statistic on both sides.
    stats_used = {name: systems[name].get("reported_statistic", statistic) for name in (base_name, cand_name)}
    same_statistic = len(set(stats_used.values())) == 1 and set(stats_used.values()) == {statistic}
    builder.test("identical_statistic", "benchmark_design", same_statistic, observed=stats_used)
    if not same_statistic:
        builder.add("bench.statistic_mismatch", f"The comparison mixes summary statistics: {stats_used} (claim says {statistic})",
                    statistics=stats_used)
        builder.counterexample("bench.statistic_mismatch", {"claim_statistic": statistic}, "same statistic for both systems",
                               stats_used, "Best-case versus average comparison", "claim_audit")

    # Cost accounting.
    base_includes, cand_includes = set(base.get("includes", [])), set(cand.get("includes", []))
    omitted = sorted(base_includes - cand_includes)
    builder.test("overhead_accounting", "benchmark_design", not omitted, observed=omitted)
    if omitted:
        builder.add("bench.excludes_overhead", f"The candidate's measurement omits costs the baseline includes: {', '.join(omitted)}",
                    omitted=omitted)
        builder.counterexample("bench.excludes_overhead", {"omitted": omitted}, "same costs measured", {"candidate": sorted(cand_includes)},
                               "Unequal cost accounting", "claim_audit")

    base_samples, cand_samples = [float(x) for x in base["samples"]], [float(x) for x in cand["samples"]]
    builder.metrics = {"baseline_runs": len(base_samples), "candidate_runs": len(cand_samples)}
    if min(len(base_samples), len(cand_samples)) < int(artifact.get("min_runs", MIN_RUNS)):
        builder.add("bench.insufficient_runs", f"Only {min(len(base_samples), len(cand_samples))} repeated runs; "
                    f"at least {artifact.get('min_runs', MIN_RUNS)} are needed to estimate variation")
        return builder.build()

    fn = STATISTICS[statistic]
    base_value, cand_value = fn(base_samples), fn(cand_samples)
    speedup = base_value / cand_value if claim.get("direction", "lower_is_better") == "lower_is_better" else cand_value / base_value
    builder.metrics.update({"baseline_value": base_value, "candidate_value": cand_value, "recomputed_speedup": speedup})
    claimed = claim.get("speedup")
    if claimed is not None:
        ok = abs(speedup - float(claimed)) <= max(0.02 * speedup, 0.01)
        builder.test("speedup", "recomputation", ok, expected=speedup, observed=claimed)
        if not ok:
            builder.add("bench.speedup_mismatch", f"The claim states {claimed}x but the samples give {speedup:.3f}x ({statistic})",
                        claimed=claimed, recomputed=speedup)
            builder.counterexample("bench.speedup_mismatch", {"statistic": statistic}, round(speedup, 4), claimed,
                                   "Speedup recomputed from raw samples", "recomputation")

    # Variation: the improvement must be distinguishable from run-to-run noise.
    low, high = _bootstrap_ratio(base_samples, cand_samples, statistic) if claim.get("direction", "lower_is_better") == "lower_is_better" \
        else tuple(1 / x for x in reversed(_bootstrap_ratio(cand_samples, base_samples, statistic)))
    welch_p = welch(base_samples, cand_samples)["p"]
    builder.metrics.update({"speedup_interval_95": [low, high], "welch_p": welch_p})
    distinguishable = low > 1.0 and welch_p < 0.05 if speedup > 1 else True
    builder.test("variance", "recomputation", distinguishable, expected="95% interval above 1", observed=[low, high])
    if speedup > 1 and not distinguishable:
        builder.add("bench.variance_ignored", f"The {speedup:.2f}x improvement has a 95% bootstrap interval of [{low:.2f}, {high:.2f}] "
                    f"and Welch p={welch_p:.3g}: it is not separable from run-to-run variation")
        builder.counterexample("bench.variance_ignored", {"runs": [len(base_samples), len(cand_samples)]},
                               "interval above 1.0", [low, high], "Noise-level difference reported as improvement", "bootstrap")
    builder.assurance = ASSURANCE_RECOMPUTED
    return builder.build()


# ---- reproduction -----------------------------------------------------------------------------------

def _last_json(stdout: str):
    for line in reversed(stdout.strip().splitlines()):
        line = line.strip()
        if line.startswith("{") or line.startswith("["):
            try:
                return json.loads(line)
            except json.JSONDecodeError:
                continue
    return None


def check_reproduction(artifact: dict, sandbox: Sandbox | None = None) -> dict:
    """Run the experiment twice in fresh sandboxes with different hash seeds and compare."""
    sandbox = sandbox or Sandbox()
    builder = ResultBuilder("experimental_reproducibility", artifact.get("id", "reproduction"))
    builder.sandbox = sandbox.describe()
    builder.quality = {"deterministic_validators": True, "hash_pinned_inputs": True, "isolated_execution": True,
                       "independently_reproduced": False}
    files, entry = artifact["files"], artifact.get("entry", "experiment.py")
    timeout = float(artifact.get("timeout", 30))
    runs = [sandbox.run_python(files, entry, hashseed=seed, timeout=timeout) for seed in artifact.get("hashseeds", ("0", "1"))]
    builder.reproducibility = {"status": "unknown", "runs": len(runs), "hashseeds": list(artifact.get("hashseeds", ("0", "1"))),
                               "isolation": sandbox.isolation, "seconds": [round(r.seconds, 3) for r in runs]}

    violations = sorted({v for r in runs for v in r.violations})
    if violations:
        builder.add("repro.sandbox_violation", "The experiment attempted: " + "; ".join(violations[:3]), violations=violations)
        builder.test("sandbox_clean", "reproduction", False, observed=violations)
        builder.reproducibility["status"] = "not_reproducible"
        return builder.build()
    crashed = [r for r in runs if r.returncode != 0 or r.timed_out]
    if crashed:
        r = crashed[0]
        tail = (r.stderr.strip().splitlines() or [""])[-1][:200]
        builder.add("repro.crash", "The experiment " + ("timed out" if r.timed_out else f"exited with code {r.returncode}") + f": {tail}")
        builder.test("completes", "reproduction", False, observed=tail)
        builder.reproducibility["status"] = "not_reproducible"
        return builder.build()

    identical = len({r.stdout for r in runs}) == 1
    builder.test("identical_output", "reproduction", identical,
                 expected=runs[0].stdout[:200], observed=runs[-1].stdout[:200])
    builder.quality["independently_reproduced"] = identical
    if not identical:
        builder.add("repro.output_differs", "Two independent executions produced different output; the reported result is not reproducible",
                    outputs=[r.stdout[:200] for r in runs])
        builder.counterexample("repro.output_differs", {"hashseeds": list(artifact.get("hashseeds", ("0", "1")))}, runs[0].stdout[:200],
                               runs[-1].stdout[:200], "Same code, different output", "re_execution")
        builder.reproducibility["status"] = "not_reproducible"
        return builder.build()
    builder.reproducibility["status"] = "reproduced"
    builder.reproducibility["output_sha256"] = digest(runs[0].stdout)

    produced = _last_json(runs[0].stdout)
    claimed = artifact.get("claimed", {})
    for key, spec in claimed.items():
        value, tolerance = (spec["value"], float(spec.get("tolerance", 0.0))) if isinstance(spec, dict) else (spec, 0.0)
        observed = produced.get(key) if isinstance(produced, dict) else None
        if isinstance(value, (int, float)) and isinstance(observed, (int, float)):
            ok = abs(observed - value) <= tolerance + 1e-12
        else:
            ok = observed == value
        builder.test(f"claim:{key}", "reproduction", ok, expected=value, observed=observed)
        if not ok:
            builder.add("repro.claim_mismatch", f"The experiment yields {key}={observed!r} but the report states {value!r}",
                        subject=key, claimed=value, observed=observed)
            builder.counterexample("repro.claim_mismatch", {"key": key}, value, observed,
                                   "Reported number not reproduced", "re_execution")
    if not claimed:
        builder.notes.append("No numeric claim was supplied; only determinism was checked.")
    builder.assurance = ASSURANCE_TESTED if claimed else ASSURANCE_NONE
    return builder.build()


def verify_benchmark_artifact(artifact: dict, sandbox: Sandbox | None = None) -> dict:
    kind = artifact.get("kind")
    if kind == "dataset_split":
        return check_split(artifact)
    if kind == "benchmark_claim":
        return check_benchmark(artifact)
    if kind == "reproduction":
        return check_reproduction(artifact, sandbox)
    builder = ResultBuilder("benchmark_integrity", artifact.get("id", "unknown"))
    builder.add("claim.requires_human_judgment", f"Unknown benchmark artifact kind: {kind!r}")
    return builder.build()
