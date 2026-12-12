"""Validate the task and plan before creating any workspaces."""

import hashlib
import json
import math
import re
from pathlib import PurePosixPath
from typing import Any

MAX_FILE_BYTES = 256 * 1024
SUPERVISORS = ("claude", "codex")
CHECK_KINDS = ("code", "test", "math", "benchmark", "reproducibility")


class SwarmError(Exception):
    """A task, configuration, or runtime error suitable for the CLI."""


class Unavailable(SwarmError):
    """A provider or its remaining capacity is temporarily unavailable."""


def canonical(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def digest(value: Any) -> str:
    return hashlib.sha256(canonical(value).encode()).hexdigest()


def require(condition: bool, message: str) -> None:
    if not condition:
        raise SwarmError(message)


def object_fields(value: Any, required: set[str], optional: set[str], name: str) -> None:
    require(isinstance(value, dict), f"{name} must be an object")
    require(required <= value.keys(), f"{name} missing fields: {sorted(required - value.keys())}")
    require(value.keys() <= required | optional, f"{name} has unknown fields: {sorted(value.keys() - required - optional)}")


def string(value: Any, name: str) -> str:
    require(isinstance(value, str) and bool(value.strip()) and "\x00" not in value, f"{name} must be nonempty text")
    return value


def identifier(value: Any, name: str) -> str:
    require(bool(re.fullmatch(r"[a-z][a-z0-9_-]{0,63}", string(value, name))), f"Invalid {name}: {value}")
    return value


def artifact_path(value: Any) -> str:
    string(value, "artifact path")
    parts = value.split("/")
    require(
        len(value) <= 200 and all(
            part.casefold() not in (".", "..", ".git") and re.fullmatch(r"[A-Za-z0-9_.-]+", part)
            for part in parts
        ),
        f"Invalid relative artifact path: {value}",
    )
    return PurePosixPath(value).as_posix()


def strings(value: Any, name: str, *, nonempty: bool = False) -> list[str]:
    require(isinstance(value, list) and (bool(value) or not nonempty), f"{name} must be a list")
    return [string(item, name) for item in value]


def files(value: Any) -> dict[str, str]:
    require(isinstance(value, dict), "Files must be an object mapping paths to UTF-8 text")
    for path, content in value.items():
        artifact_path(path)
        require(isinstance(content, str), f"Artifact {path} must be text")
        try:
            size = len(content.encode("utf-8"))
        except UnicodeEncodeError as exc:
            raise SwarmError(f"Artifact {path} contains invalid UTF-8") from exc
        require(size <= MAX_FILE_BYTES, f"Artifact {path} exceeds {MAX_FILE_BYTES} bytes")
    return value


def disjoint_paths(paths: list[str]) -> None:
    ordered = sorted(path.casefold() for path in paths)
    known = set(ordered)
    require(len(ordered) == len(known), "Artifact paths must be unique, including on case-insensitive filesystems")
    for path in ordered:
        require(
            all(parent.as_posix() not in known for parent in PurePosixPath(path).parents),
            f"Artifact path is also a directory: {path}",
        )


def bounded_int(value: Any, minimum: int, maximum: int, name: str) -> int:
    require(type(value) is int and minimum <= value <= maximum, f"{name} must be an integer in [{minimum}, {maximum}]")
    return value


def finite_number(value: Any) -> bool:
    return type(value) in (int, float) and abs(value) < math.inf


def validate_spec(spec: Any) -> dict:
    object_fields(spec, {"objective", "outputs", "checks"}, {"inputs", "verification_inputs", "scientific_checks"}, "task")
    string(spec["objective"], "objective")
    inputs = files(spec.get("inputs", {}))
    verification_inputs = files(spec.get("verification_inputs", {}))
    outputs = [artifact_path(path) for path in strings(spec["outputs"], "outputs", nonempty=True)]
    disjoint_paths([*inputs, *verification_inputs, *outputs])
    checks = spec["checks"]
    require(isinstance(checks, list) and (bool(checks) or bool(spec.get("scientific_checks"))),
            "Provide at least one independent check")
    names = set()
    for check in checks:
        object_fields(
            check, {"id", "kind", "argv"}, {"timeout", "stdout", "metrics", "stable_stdout"}, "check"
        )
        name = identifier(check["id"], "check ID")
        require(name not in names, f"Duplicate check ID: {name}")
        names.add(name)
        require(check["kind"] in CHECK_KINDS, f"Unknown check kind: {check['kind']}")
        strings(check["argv"], "check argv", nonempty=True)
        bounded_int(check.get("timeout", 30), 1, 600, "check timeout")
        require(type(check.get("stable_stdout", True)) is bool, "stable_stdout must be boolean")
        if "stdout" in check:
            require(isinstance(check["stdout"], str), "Expected stdout must be text")
        if "metrics" in check:
            metrics = check["metrics"]
            require(isinstance(metrics, dict) and bool(metrics), "metrics must be a nonempty object")
            for key, bounds in metrics.items():
                string(key, "metric name")
                object_fields(bounds, set(), {"min", "max"}, "metric bounds")
                require(bool(bounds) and all(finite_number(n) for n in bounds.values()), "Metric bounds must be finite")
                require(bounds.get("min", -math.inf) <= bounds.get("max", math.inf), "Metric min exceeds max")
    validated = {
        "objective": spec["objective"], "inputs": inputs, "verification_inputs": verification_inputs,
        "outputs": outputs, "checks": checks,
    }
    if "scientific_checks" in spec:
        from .verification.integration import validate_checks

        validated["scientific_checks"] = validate_checks(spec["scientific_checks"], outputs, inputs, verification_inputs)
    return validated


def validate_plan(plan: Any, spec: dict, capabilities: set[str], workers: set[str] | None = None) -> dict:
    object_fields(plan, {"tasks"}, set(), "plan")
    tasks = plan["tasks"]
    require(isinstance(tasks, list) and 1 <= len(tasks) <= 100, "Plan must contain 1–100 tasks")
    known = set()
    outputs = []
    for item in tasks:
        object_fields(
            item, {"id", "instruction", "capability", "depends_on", "outputs"},
            {"executor", "max_attempts", "worker_candidates"}, "plan task",
        )
        name = identifier(item["id"], "task ID")
        require(name not in known, f"Duplicate task ID: {name}")
        known.add(name)
        string(item["instruction"], "task instruction")
        capability = identifier(item["capability"], "task capability")
        executor = item.get("executor", "worker")
        require(executor in ("worker", *SUPERVISORS), f"Invalid executor: {executor}")
        require(executor != "worker" or capability in capabilities, f"No worker for capability: {capability}")
        bounded_int(item.get("max_attempts", 3), 1, 10, "max_attempts")
        if "worker_candidates" in item:
            candidates = strings(item["worker_candidates"], "worker candidates", nonempty=True)
            require(executor == "worker" and len(candidates) == len(set(candidates))
                    and (workers is None or set(candidates) <= workers), f"Unknown or duplicate worker candidate for {name}")
        dependencies = strings(item["depends_on"], "dependencies")
        require(len(dependencies) == len(set(dependencies)), f"Duplicate dependency for {name}")
        outputs.extend(artifact_path(path) for path in strings(item["outputs"], "task outputs", nonempty=True))
    require(sorted(outputs) == sorted(spec["outputs"]), "Plan must assign each declared output exactly once")
    require(all(set(item["depends_on"]) <= known for item in tasks), "Plan references an unknown dependency")
    done = set()
    while done != known:
        ready = {
            item["id"] for item in tasks
            if item["id"] not in done and set(item["depends_on"]) <= done
        }
        require(bool(ready), "Plan contains a dependency cycle")
        done.update(ready)
    return {"tasks": tasks}


def validate_review(review: Any, tasks: set[str] | None = None) -> dict:
    object_fields(review, {"approve", "reason"}, {"revisions"} if tasks is not None else set(), "review")
    require(type(review["approve"]) is bool, "Review approval must be boolean")
    string(review["reason"], "review reason")
    if "revisions" in review:
        revisions = review["revisions"]
        require(isinstance(revisions, dict) and revisions.keys() <= tasks, "Revisions must use existing task IDs")
        require(not review["approve"] or not revisions, "An approval cannot include required revisions")
        for instruction in revisions.values():
            string(instruction, "revision instruction")
    return review
