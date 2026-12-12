"""Independent verification against operator-owned commands and expectations."""

import hashlib
import json
import math
import platform
from pathlib import Path

from . import algorithm_trial, demo, discovery, objectives, remote_trial
from .model import SwarmError, digest, finite_number, require
from .runtime import Docker, host_demo, unchanged, workspace


def manifest(contents: dict[str, str]) -> dict[str, str]:
    return {name: hashlib.sha256(text.encode("utf-8")).hexdigest() for name, text in sorted(contents.items())}


def _metrics(output: str, bounds: dict) -> None:
    try:
        measured = json.loads(output)
    except ValueError as exc:
        raise SwarmError("Benchmark output is not JSON") from exc
    require(isinstance(measured, dict), "Metric output must be a JSON object")
    for key, limits in bounds.items():
        value = measured.get(key)
        require(finite_number(value), f"Missing or non-finite metric: {key}")
        require(limits.get("min", -math.inf) <= value <= limits.get("max", math.inf), f"Metric out of bounds: {key}")


def verify(
    spec: dict, outputs: dict[str, str], root: Path, docker: Docker, image: str | None,
    *, log, label: str,
) -> dict:
    if image is None:
        # Only the exact bundled code and commands may use host Python.
        bundled = spec == demo.SPEC and outputs == demo.OUTPUTS
        # The bundled, operator-owned document check reads Markdown as text. Its only
        # executable input is the exact checked-in verifier, never a model artifact.
        documents = spec == objectives.spec(spec["objective"]) and outputs.keys() == set(objectives.OUTPUTS)
        public_data = (remote_trial.matches(spec) and not spec["checks"] and remote_trial.valid_artifacts(outputs)
                       and {check["output"] for check in spec.get("scientific_checks", [])
                            if check["kind"] == "artifact" and check["artifact_kind"] == "identity"} == outputs.keys()
                       and len(spec["scientific_checks"]) == len(outputs))
        algorithms = (algorithm_trial.matches(spec) and not spec["checks"]
                      and {check["output"] for check in spec.get("scientific_checks", [])
                           if check["kind"] == "bounded_algorithm"} == outputs.keys())
        literature = (discovery.matches(spec) and not spec["checks"]
                      and {check["output"] for check in spec.get("scientific_checks", [])
                           if check["kind"] == "literature_discovery"} == outputs.keys())
        require(bundled or documents or public_data or algorithms or literature,
                "Host execution requires trusted bundled checks and fixed data inputs")
    input_files = {**spec["inputs"], **spec["verification_inputs"]}
    contents = {**input_files, **outputs}
    checks = []
    for check in spec["checks"]:
        check_id = check["id"]
        stable = check.get("stable_stdout", True)
        log("check_started", {"check": check_id, "phase": label})
        observations = []
        errors = []
        for iteration in (1, 2):
            local = workspace(root, f"{label}-{check_id}-{iteration}", contents)
            try:
                argv = check["argv"]
                timeout = check.get("timeout", 30)
                result = docker.run(image, argv, local, timeout) if image else host_demo(argv, local, timeout)
                observations.append(result.stdout)
                if result.code:
                    detail = result.stderr.strip()[-2000:]
                    raise SwarmError(f"Command exited with code {result.code}" + (f"\n{detail}" if detail else ""))
                if "stdout" in check:
                    require(result.stdout == check["stdout"], "Standard output differs from the expected value")
                if "metrics" in check:
                    _metrics(result.stdout, check["metrics"])
                unchanged(local, contents)
            except SwarmError as exc:
                errors.append(f"Pass {iteration}: {exc}")
        if stable and len(observations) == 2 and observations[0] != observations[1]:
            errors.append("Standard output differs between fresh workspaces")
        receipt = {
            "id": check_id, "kind": check["kind"], "passed": not errors,
            "stdout": observations[0] if observations and stable else None, "errors": errors,
        }
        checks.append(receipt)
        log("check_finished", {"check": check_id, "phase": label, "passed": receipt["passed"], "errors": errors})
    report = {
        "passed": all(check["passed"] for check in checks), "checks": checks, "artifact_sha256": manifest(outputs),
        "input_sha256": manifest(input_files), "task_sha256": digest(spec),
        "verifier": image or f"python:{platform.python_version()}",
    }
    return {**report, "result_sha256": digest(report)}
