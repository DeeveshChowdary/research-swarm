"""Bind orchestrator artifacts to operator-selected verification contracts."""

import json
from itertools import product

from ..model import SwarmError, artifact_path, bounded_int, digest, identifier, object_fields, require, strings
from . import ARTIFACT_KINDS, verify_artifact
from .code_check import Challenge, CodeSpec, CodeVerifier, Implementation
from .contracts import ASSURANCE_TESTED, REJECTED, ResultBuilder
from .generators import Args, Ints, ListOf
from .supervisor import AcceptancePolicy
from .workflow import evaluate_reports, feedback_from

ARTIFACT_CONTRACTS = {
    "math": "mathematical_correctness", "stats": "statistical_validity", "benchmark": "benchmark_integrity",
    "claims": "claim_evidence", "references": "reference_integrity", "novelty": "novelty_prior_art",
}
TRUSTED_FIELDS = {
    "claim_bundle": {"artifacts", "results", "assumptions"},
    "references": {"corpus", "reference_date"},
    "statistical_claim": {"data"},
    "benchmark_claim": {"systems", "provenance"},
    "dataset_split": {"train", "eval", "manifest"},
}


def contract_name(check: dict) -> str:
    if check["kind"] in ("code", "bounded_algorithm"):
        return "code_correctness"
    if check["kind"] == "literature_discovery":
        return "reference_integrity"
    if check["artifact_kind"] == "reproduction":
        return "experimental_reproducibility"
    return ARTIFACT_CONTRACTS[ARTIFACT_KINDS[check["artifact_kind"]]]


def validate_checks(checks, outputs: list[str], public: dict, private: dict) -> list[dict]:
    require(isinstance(checks, list) and len(checks) <= 32, "scientific_checks must be a list of at most 32 contracts")
    ids = set()
    for check in checks:
        object_fields(check, {"id", "kind", "output"},
                      {"function", "oracle", "arguments", "examples", "exhaustive", "artifact_kind", "trusted", "support",
                       "problem"},
                      "scientific check")
        name = identifier(check["id"], "scientific check ID")
        require(name not in ids, f"Duplicate scientific check: {name}")
        ids.add(name)
        require(artifact_path(check["output"]) in outputs, f"Scientific check {name} must target a declared output")
        if check["kind"] == "bounded_algorithm":
            from ..algorithm_trial import PROBLEMS

            object_fields(check, {"id", "kind", "output", "problem"}, set(), "bounded algorithm check")
            require(check["problem"] in PROBLEMS and check["output"].endswith(".json"),
                    "Bounded algorithm checks require a known puzzle and a JSON output")
        elif check["kind"] == "literature_discovery":
            from ..discovery import ASSIGNMENTS, CORPUS, parse_assignment

            object_fields(check, {"id", "kind", "output"}, set(), "literature discovery check")
            require({ASSIGNMENTS, CORPUS} <= public.keys() and check["output"] == name + ".json",
                    "Literature check requires the retrieved corpus and matching assignment")
            parse_assignment(public, name, outputs)
        elif check["kind"] == "code":
            object_fields(check, {"id", "kind", "output", "function", "oracle", "arguments"},
                          {"examples", "exhaustive", "support"}, "scientific code check")
            require(check["output"].endswith(".py") and "/" not in check["output"], "Code contract needs a top-level Python output")
            oracle = artifact_path(check["oracle"])
            require(oracle in private and oracle.endswith(".py") and "/" not in oracle, "Oracle must be a private top-level Python input")
            identifier(check["function"], "contract function")
            require(check["function"].isidentifier(), "Invalid Python function name")
            arguments = check["arguments"]
            require(isinstance(arguments, list) and 1 <= len(arguments) <= 8, "Provide 1–8 argument generators")
            for arg in arguments:
                object_fields(arg, {"kind", "min", "max"}, {"max_length"}, "argument")
                require(arg["kind"] in ("integer", "integer_list"), "Unsupported argument generator")
                bounded_int(arg["min"], -1000000, 1000000, "argument minimum")
                bounded_int(arg["max"], arg["min"], 1000000, "argument maximum")
                if arg["kind"] == "integer_list":
                    bounded_int(arg.get("max_length", 24), 1, 64, "argument max_length")
                else:
                    require("max_length" not in arg, "Only lists have max_length")
            examples = check.get("examples", [])
            require(isinstance(examples, list) and len(examples) <= 100, "Provide at most 100 published examples")
            for example in examples:
                object_fields(example, {"args", "expected"}, set(), "contract example")
                require(in_domain(example["args"], arguments), "Published example outside the contract domain")
            if "exhaustive" in check:
                exhaustive = check["exhaustive"]
                object_fields(exhaustive, {"min", "max", "max_length"}, set(), "exhaustive scope")
                require(len(arguments) == 1 and arguments[0]["kind"] == "integer_list", "Exhaustive scope needs one integer list")
                arg = arguments[0]
                low = bounded_int(exhaustive["min"], arg["min"], arg["max"], "exhaustive min")
                high = bounded_int(exhaustive["max"], low, arg["max"], "exhaustive max")
                length = bounded_int(exhaustive["max_length"], 1, arg.get("max_length", 24), "exhaustive max length")
                require(sum((high - low + 1) ** size for size in range(length + 1)) <= 5000,
                        "Exhaustive scope exceeds 5,000 cases")
            support = strings(check.get("support", []), "contract support files")
            require(set(support) <= set(public) | set(outputs) and check["output"] not in support,
                    "Support files must be declared inputs or other outputs")
        else:
            object_fields(check, {"id", "kind", "output", "artifact_kind"}, {"trusted"}, "scientific artifact check")
            kind = check["artifact_kind"]
            require(check["kind"] == "artifact" and kind in ARTIFACT_KINDS, "Unknown scientific artifact kind")
            require(check["output"].endswith(".json"), "Scientific artifacts must be JSON")
            # A model must not verify a claim or reference by manufacturing its own evidence database.
            require(kind not in ("claim_bundle", "references") or "trusted" in check,
                    "Claims and reference contracts require private operator evidence")
            if "trusted" in check:
                trusted = artifact_path(check["trusted"])
                require(trusted in private and kind in TRUSTED_FIELDS, "Invalid private artifact evidence source")
                value = parse_object(private[trusted])
                require(value.keys() <= TRUSTED_FIELDS[kind], "Private evidence contains an unsupported field")
    return checks


def parse_object(text: str) -> dict:
    try:
        value = json.loads(text)
        require(isinstance(value, dict), "Scientific artifact must be a JSON object")
        digest(value)
    except (TypeError, ValueError, RecursionError) as exc:
        raise SwarmError("Invalid scientific JSON artifact") from exc
    return value


def in_domain(values, arguments: list[dict]) -> bool:
    if not isinstance(values, list) or len(values) != len(arguments):
        return False
    for value, arg in zip(values, arguments):
        def integer(item):
            return type(item) is int and arg["min"] <= item <= arg["max"]
        if arg["kind"] == "integer":
            if not integer(value):
                return False
        elif not (isinstance(value, list) and len(value) <= arg.get("max_length", 24)
                  and all(integer(item) for item in value)):
            return False
    return True


def code_task(check: dict, spec: dict, run_outputs: dict, producer: dict):
    from .workflow import Proposal, Task

    gens = []
    for arg in check["arguments"]:
        integer = Ints(arg["min"], arg["max"])
        gens.append(integer if arg["kind"] == "integer" else ListOf(integer, max_len=arg.get("max_length", 24)))
    oracle_file = check["oracle"]
    oracle = Implementation("operator oracle", {oracle_file: spec["verification_inputs"][oracle_file]},
                            function=check["function"], entry_file=oracle_file)
    examples = [(row["args"], row["expected"]) for row in check.get("examples", [])]
    contract = CodeSpec(check["id"], Args(*gens), function=check["function"], examples=examples, oracle=oracle)
    if "exhaustive" in check:
        scope = check["exhaustive"]
        length = scope["max_length"]
        alphabet = range(scope["min"], scope["max"] + 1)

        def enumerate_cases():
            for size in range(length + 1):
                for values in product(alphabet, repeat=size):
                    yield [list(values)]

        contract.exhaustive = (f"integer lists of length ≤ {length} over {scope['min']}…{scope['max']}", enumerate_cases)
    task = Task(check["id"], check["output"], spec["objective"], contract)
    candidate = check["output"]
    staged = {**spec["inputs"], **run_outputs}
    files = {path: staged[path] for path in (candidate, *check.get("support", []))}
    return task, Proposal(Implementation(
        candidate, files, function=check["function"], entry_file=candidate, author=digest(producer),
    ))


def _invalid(check: dict, message: str, *, blocking: bool = False) -> dict:
    builder = ResultBuilder(contract_name(check), check["id"])
    builder.add("code.spec_error", message, severity="blocking" if blocking else None)
    return builder.build()


def artifact_report(check: dict, spec: dict, output: str, sandbox) -> dict:
    kind = check["artifact_kind"]
    try:
        artifact = parse_object(output)
        require(artifact.get("kind") == kind, f"Expected the {kind} contract")
    except SwarmError as exc:
        return _invalid(check, str(exc), blocking=True)
    if kind in ("claim_bundle", "references"):
        for field in TRUSTED_FIELDS[kind]:
            artifact.pop(field, None)
    if "trusted" in check:
        artifact.update(parse_object(spec["verification_inputs"][check["trusted"]]))
    try:
        if kind == "reproduction":
            artifact["hashseeds"] = ["0", "1"]
            artifact["timeout"] = bounded_int(artifact.get("timeout", 30), 1, 120, "reproduction timeout")
            require(artifact.get("entry", "experiment.py") in artifact["files"], "Experiment entry must be an output file")
        report = verify_artifact(artifact, sandbox)
    except (SwarmError, TypeError, ValueError, KeyError, IndexError, ArithmeticError, RecursionError, AttributeError):
        return _invalid(check, f"Invalid input for the {kind} contract", blocking=True)
    report["subject"] = check["id"]
    report["sha256"] = digest({key: val for key, val in report.items() if key != "sha256"})
    return report


def operator_report(receipt: dict, container: bool) -> dict:
    builder = ResultBuilder("operator_checks", "operator-checks")
    builder.assurance = ASSURANCE_TESTED
    builder.reproducibility = {"status": "checks_repeated", "runs": 2}
    builder.sandbox = {"isolation": "container" if container else "restricted", "network": "blocked",
                       "subject": "operator commands" if container else "bundled demo fixture"}
    builder.quality = {"deterministic_validators": True, "hash_pinned_inputs": True,
                       "independently_reproduced": receipt["passed"], "isolated_execution": True}
    builder.notes.append("Assurance is limited to the declared operator checks.")
    for test in receipt["checks"]:
        builder.test(test["id"], test["kind"], test["passed"], note="\n".join(test["errors"]))
    return builder.build()


def assess(spec, outputs, receipt, sandbox, challenges, *, round_number=0) -> list[dict]:
    reports = [operator_report(receipt, sandbox.isolation == "container")] if receipt["checks"] else []
    for check in spec.get("scientific_checks", []):
        if check["kind"] == "bounded_algorithm":
            from .algorithm_check import assess as assess_algorithm

            reports.append(assess_algorithm(check["problem"], check["id"], outputs[check["output"]]))
            continue
        if check["kind"] == "literature_discovery":
            from ..discovery import assess as assess_discovery

            reports.append(assess_discovery(check, spec, outputs))
            continue
        if check["kind"] == "artifact":
            reports.append(artifact_report(check, spec, outputs[check["output"]], sandbox))
            continue
        packet = challenges[check["id"]]
        task, proposal = code_task(check, spec, outputs, packet["producer"])
        report, _ = CodeVerifier(sandbox).verify(
            task.spec, proposal.implementation, challenges=[Challenge(**item) for item in packet["cases"]],
            regression=packet.get("regression", []), round_number=round_number,
        )
        report["subject"] = check["id"]
        if not packet["cases"]:
            issue = _invalid(check, "An independent challenger produced no usable in-domain inputs")
            report["findings"].extend(issue["findings"])
            if report["status"] != REJECTED:
                report.update(status="inconclusive", assurance="none")
        report["sha256"] = digest({key: val for key, val in report.items() if key != "sha256"})
        reports.append(report)
    return reports


def stable_reports(reports: list[dict]) -> list[dict]:
    """Elapsed times are recorded for display. They are not replay evidence."""
    result = []
    for report in reports:
        replay = {**report, "reproducibility": dict(report["reproducibility"])}
        replay["reproducibility"].pop("seconds", None)
        replay.pop("sha256")
        result.append({**replay, "sha256": digest(replay)})
    return result


def decide(run: str, spec: dict, reports: list[dict], container: bool, opinions, *, history=None):
    required = [contract_name(check) for check in spec.get("scientific_checks", [])]
    if spec["checks"]:
        required.insert(0, "operator_checks")
    return evaluate_reports(run, stable_reports(reports), AcceptancePolicy(
        required_contracts=tuple(dict.fromkeys(required)),
        required_isolation="container" if container else "restricted",
    ), opinions, history=history)


def revision_evidence(reports: list[dict]) -> dict:
    return {report["subject"]: feedback_from(report) for report in reports if report["status"] != "verified"}
