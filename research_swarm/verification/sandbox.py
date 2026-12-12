"""Credential-free execution of untrusted code, plus the value codec shared with the runner.

Two backends share one interface:

* `container`: the existing hardened `runtime.Docker` (no network, read-only root, dropped
  capabilities, memory/pid limits). Used when a pinned image is supplied.
* `restricted`: a host subprocess with an empty environment, a throwaway workspace, resource limits
  and an audit-hook guard (`_guard.py`). It blocks network, process creation, native loading and file
  access outside the workspace, and records every attempted violation. It is hardening, not a
  security boundary against code written to defeat it, and reports are labelled accordingly.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass, field
from fractions import Fraction
from pathlib import Path
from typing import Any

from ..model import SwarmError
from ..runtime import write_files

HERE = Path(__file__).parent
GUARD = "_swarm_guard.py"
RUNNER = "_swarm_runner.py"
RESERVED = {GUARD, RUNNER}
MAX_CAPTURE = 8 * 1024 * 1024
VIOLATION = re.compile(r"^SWARM_SANDBOX_VIOLATION (.*)$", re.MULTILINE)
# Restrict import paths without -I/-E, which also disables PYTHONHASHSEED.
PYTHON_FLAGS = ["-S", "-s", "-P", "-B"]


@dataclass
class SandboxResult:
    returncode: int | None
    stdout: str
    stderr: str
    timed_out: bool = False
    violations: list[str] = field(default_factory=list)
    isolation: str = "restricted"
    seconds: float = 0.0


def encode_value(value: Any) -> Any:
    """Host-side encoding of inputs: JSON-native values, tuples tagged, Fractions tagged."""
    if isinstance(value, tuple):
        return {"__tuple__": [encode_value(item) for item in value]}
    if isinstance(value, Fraction):
        return {"__fraction__": [value.numerator, value.denominator]}
    if isinstance(value, list):
        return [encode_value(item) for item in value]
    if isinstance(value, dict):
        return {str(key): encode_value(item) for key, item in value.items()}
    return value


def _freeze(value: Any) -> Any:
    return tuple(_freeze(item) for item in value) if isinstance(value, list) else value


def decode_value(value: Any) -> Any:
    """Decode runner output into comparable Python values. Sets become frozensets."""
    if isinstance(value, list):
        return [decode_value(item) for item in value]
    if isinstance(value, dict):
        if "__fraction__" in value:
            return Fraction(*value["__fraction__"])
        if "__float__" in value:
            return float(value["__float__"])
        if "__set__" in value:
            return frozenset(_freeze(decode_value(item)) for item in value["__set__"])
        if "__dict__" in value:
            return {_freeze(decode_value(k)): decode_value(v) for k, v in value["__dict__"]}
        if "__bytes__" in value:
            return bytes.fromhex(value["__bytes__"])
        if "__repr__" in value:
            return ("unrepresentable", value["__repr__"])
        return {key: decode_value(item) for key, item in value.items()}
    return value


class Sandbox:
    """`run_python` executes one script with the given files and returns captured output."""

    def __init__(self, *, docker=None, image: str | None = None, memory_mb: int = 512) -> None:
        require_pair = (docker is None) == (image is None)
        if not require_pair:
            raise SwarmError("Provide both a Docker client and an image, or neither")
        self.docker = docker
        self.image = image
        self.memory_mb = memory_mb

    @property
    def isolation(self) -> str:
        return "container" if self.docker else "restricted"

    def describe(self) -> dict:
        info = {
            "isolation": self.isolation, "credentials": "none: empty environment", "network": "blocked",
            "python": ".".join(map(str, sys.version_info[:3])),
        }
        if self.docker:
            info["image"] = self.image
            del info["python"]
        else:
            info["memory_limit_enforced"] = sys.platform.startswith("linux")
            info["note"] = "Host hardening via resource limits and an audit hook. Use a container for hostile code."
        return info

    def run_python(
        self, files: dict[str, str], entry: str, args: list[str] | None = None, *,
        stdin: str = "", hashseed: str = "0", timeout: float = 30,
    ) -> SandboxResult:
        for name in files:
            if name in RESERVED or name.startswith("_swarm_"):
                raise SwarmError(f"Reserved file name: {name}")
        started = time.monotonic()
        with tempfile.TemporaryDirectory(prefix="swarm-verify-") as scratch:
            work = Path(scratch).resolve() / "work"
            work.mkdir()
            write_files(work, files)
            shutil.copyfile(HERE / "_guard.py", work / GUARD)
            shutil.copyfile(HERE / "_case_runner.py", work / RUNNER)
            argv = [str(max(1, int(timeout) + 2)), "16", entry, *(args or [])]
            if self.docker:
                result = self._container(work, argv, stdin, hashseed, timeout)
            else:
                result = self._host(work, argv, stdin, hashseed, timeout)
        result.seconds = time.monotonic() - started
        result.violations = VIOLATION.findall(result.stderr)
        return result

    def _container(self, work: Path, argv: list[str], stdin: str, hashseed: str, timeout: float) -> SandboxResult:
        try:
            outcome = self.docker.run(
                self.image, ["python", *PYTHON_FLAGS, GUARD, *argv], work, int(timeout) + 5, network="none",
                env={"PYTHONHASHSEED": hashseed}, stdin=stdin,
            )
        except SwarmError as exc:
            return SandboxResult(None, "", str(exc), timed_out="timed out" in str(exc), isolation="container")
        return SandboxResult(outcome.code, outcome.stdout, outcome.stderr, isolation="container")

    def _host(self, work: Path, argv: list[str], stdin: str, hashseed: str, timeout: float) -> SandboxResult:
        # No inherited environment: API keys, tokens, HOME and PATH never reach the candidate.
        env = {"PYTHONHASHSEED": hashseed, "PYTHONDONTWRITEBYTECODE": "1", "TZ": "UTC", "LC_ALL": "C",
               "HOME": str(work), "TMPDIR": str(work)}
        with tempfile.TemporaryFile() as request, tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err:
            request.write(stdin.encode())
            request.seek(0)
            process = subprocess.Popen(
                [sys.executable, *PYTHON_FLAGS, GUARD, *argv], cwd=work, env=env, stdin=request,
                stdout=out, stderr=err, start_new_session=True,
            )
            timed_out = False
            try:
                process.wait(timeout)
            except subprocess.TimeoutExpired:
                timed_out = True
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                process.wait()
            finally:
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except (ProcessLookupError, PermissionError):
                    pass
            out.seek(0)
            err.seek(0)
            return SandboxResult(
                process.returncode, out.read(MAX_CAPTURE).decode("utf-8", "replace"),
                err.read(MAX_CAPTURE).decode("utf-8", "replace"), timed_out=timed_out,
            )

    def run_cases(
        self, files: dict[str, str], module: str, function: str, cases: list, *,
        hashseed: str = "0", case_timeout: float = 2.0, batch_timeout: float | None = None,
    ) -> dict:
        """Run encoded cases. Returns {'loaded', 'error', 'results', 'violations', 'timed_out'}."""
        request = json.dumps({
            "module": module, "function": function, "cases": [encode_value(case) for case in cases],
            "case_timeout": case_timeout,
        }, allow_nan=False)
        budget = batch_timeout or min(300.0, 10 + len(cases) * case_timeout / 8 + 5)
        result = self.run_python(files, RUNNER, stdin=request, hashseed=hashseed, timeout=budget)
        outcome: dict[str, Any] = {
            "loaded": False, "error": None, "results": [], "violations": result.violations,
            "timed_out": result.timed_out, "isolation": result.isolation,
        }
        line = next((l for l in reversed(result.stdout.splitlines()) if l.startswith("SWARM_RESULT ")), None)
        if line is None or result.returncode != 0 or result.timed_out:
            tail = result.stderr.strip().splitlines()[-1:] or [""]
            outcome["error"] = ("timed out after %.0fs" % budget) if result.timed_out else (
                f"process exited with code {result.returncode} without a result: {tail[0][:200]}")
            return outcome
        try:
            payload = json.loads(line[len("SWARM_RESULT "):])
            if (type(payload["loaded"]) is not bool or not isinstance(payload["results"], list)
                    or (payload["loaded"] and len(payload["results"]) != len(cases))
                    or any(not isinstance(value, dict) or type(value.get("ok")) is not bool
                           or (value["ok"] and "value" not in value)
                           or (not value["ok"] and (not isinstance(value.get("error"), str)
                                                    or not isinstance(value.get("kind"), str)))
                           for value in payload["results"])):
                raise ValueError("Invalid result shape")
        except (TypeError, ValueError, KeyError):
            outcome["error"] = "Invalid or incomplete sandbox result"
            return outcome
        outcome.update(loaded=payload["loaded"], error=payload["error"], results=payload["results"])
        return outcome


def module_name(path: str) -> str:
    if not path.endswith(".py") or "/" in path:
        raise SwarmError(f"Entry module must be a top-level .py file: {path}")
    return path[:-3]
