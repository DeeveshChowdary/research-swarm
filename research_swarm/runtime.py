"""Attempt workspaces and bounded subprocess execution."""

import os
import re
import signal
import stat
import subprocess
import sys
import tempfile
import threading
import uuid
from dataclasses import dataclass
from pathlib import Path

from .model import MAX_FILE_BYTES, SwarmError, artifact_path, files, require

MAX_PROCESS_OUTPUT = 1024 * 1024


def worker_capacity(limit: int) -> int:
    """Use no more than one local executor per CPU and reserve 2 GiB for the host."""
    cpus = os.cpu_count() or 1
    try:
        gib = os.sysconf("SC_PHYS_PAGES") * os.sysconf("SC_PAGE_SIZE") / (1024 ** 3)
    except (ValueError, OSError):
        gib = 0
    resources = max(1, int((gib - 2) / 0.75)) if gib > 0 else min(4, cpus)
    return min(limit, cpus, resources)


def workspace(parent: Path, prefix: str, contents: dict[str, str]) -> Path:
    parent.mkdir(parents=True, exist_ok=True)
    root = Path(tempfile.mkdtemp(dir=parent, prefix=f"{prefix}-"))
    write_files(root, contents)
    return root


def write_files(root: Path, contents: dict[str, str]) -> None:
    for name, text in files(contents).items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("xb") as output:
            output.write(text.encode("utf-8"))


def capture_files(root: Path, names: list[str]) -> dict[str, str]:
    require(root.is_dir() and not root.is_symlink(), f"Unsafe workspace root: {root.name}")
    result = {}
    for name in names:
        path = root / artifact_path(name)
        try:
            parent = path.parent.relative_to(root)
            for directory in (parent, *parent.parents):
                require((root / directory).is_dir() and not (root / directory).is_symlink(), f"Unsafe artifact path: {name}")
            # lstat also rejects FIFOs and devices before attempting to open them.
            info = path.lstat()
            require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1, f"Artifact must be a regular file: {name}")
            with path.open("rb") as source:
                content = source.read(MAX_FILE_BYTES + 1)
            require(len(content) <= MAX_FILE_BYTES, f"Artifact exceeds size limit: {name}")
            result[name] = content.decode("utf-8")
        except (OSError, UnicodeError) as exc:
            raise SwarmError(f"Cannot read UTF-8 artifact: {name}") from exc
    return result


def unchanged(root: Path, original: dict[str, str]) -> None:
    require(capture_files(root, list(original)) == original, "An input artifact was changed")


@dataclass
class ProcessResult:
    code: int
    stdout: str
    stderr: str = ""


def _process(
    argv: list[str], cwd: Path, env: dict[str, str], timeout: int,
    *, stdin: str = "", cleanup=None, capture_stderr: bool = False,
) -> ProcessResult:
    # Pipes are drained concurrently. Stop the process instead of accumulating unlimited output.
    with tempfile.TemporaryFile() as request:
        request.write(stdin.encode())
        request.seek(0)
        try:
            process = subprocess.Popen(
                argv, cwd=cwd, env=env, stdin=request, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                start_new_session=True,
            )
        except OSError as exc:
            raise SwarmError(f"Cannot run executable: {argv[0]}") from exc

        output = bytearray()
        errors = bytearray()
        exceeded = threading.Event()

        def kill() -> None:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass

        def drain(stream, target: bytearray | None) -> None:
            size = 0
            with stream:
                while data := stream.read1(65536):
                    size += len(data)
                    if size > MAX_PROCESS_OUTPUT:
                        exceeded.set()
                        kill()
                        return
                    if target is not None:
                        target.extend(data)

        readers = [
            threading.Thread(target=drain, args=(process.stdout, output), daemon=True),
            threading.Thread(target=drain, args=(process.stderr, errors if capture_stderr else None), daemon=True),
        ]
        for reader in readers:
            reader.start()
        try:
            process.wait(timeout)
            for reader in readers:
                reader.join(2)
            require(not any(reader.is_alive() for reader in readers), "Subprocess left an output pipe open")
            require(not exceeded.is_set(), "Subprocess exceeded the output limit")
        except BaseException as exc:
            kill()
            process.wait()
            if cleanup:
                cleanup()
            if isinstance(exc, subprocess.TimeoutExpired):
                raise SwarmError(f"Subprocess timed out after {timeout}s") from exc
            raise
        return ProcessResult(
            process.returncode, output.decode("utf-8", errors="replace"), errors.decode("utf-8", errors="replace"),
        )


def host_demo(argv: list[str], root: Path, timeout: int) -> ProcessResult:
    require(argv[0] == "python", "The bundled demo only runs Python")
    env = {"PYTHONHASHSEED": "0", "PYTHONDONTWRITEBYTECODE": "1", "TZ": "UTC", "LC_ALL": "C"}
    return _process([sys.executable, *argv[1:]], root, env, timeout, capture_stderr=True)


class Docker:
    """Mount only the current workspace. Image IDs pin both resume and replay."""

    def image_id(self, image: str) -> str:
        result = _process(
            ["docker", "image", "inspect", "--format", "{{.Id}}", "--", image],
            Path.cwd(), os.environ.copy(), 15,
        )
        resolved = result.stdout.strip()
        require(result.code == 0 and bool(re.fullmatch(r"sha256:[0-9a-f]{64}", resolved)), f"Docker image unavailable locally: {image}")
        return resolved

    def run(
        self,
        image: str,
        argv: list[str],
        root: Path,
        timeout: int,
        *,
        network: str = "none",
        env: dict[str, str] | None = None,
        stdin: str = "",
    ) -> ProcessResult:
        mount = str(root.resolve())
        require("," not in mount, "Docker workspace path cannot contain commas")
        name = "research-swarm-" + uuid.uuid4().hex
        variables = {
            "HOME": "/tmp", "PYTHONHASHSEED": "0", "PYTHONDONTWRITEBYTECODE": "1", "TZ": "UTC", "LC_ALL": "C",
            **(env or {}),
        }
        command = [
            "docker", "run", "--rm", "--pull=never", "--name", name, "-i", "--init",
            "--network", network, "--read-only", "--cap-drop", "ALL",
            "--security-opt", "no-new-privileges", "--pids-limit", "128",
            "--memory", "768m", "--cpus", "1", "--user", f"{os.getuid()}:{os.getgid()}",
            "--tmpfs", "/tmp:rw,nosuid,nodev,size=128m,mode=1777",
            "--mount", f"type=bind,src={mount},dst=/workspace", "--workdir", "/workspace",
        ]
        for variable in variables:
            command.extend(["--env", variable])

        def cleanup() -> None:
            try:
                subprocess.run(
                    ["docker", "rm", "-f", name], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                    timeout=10, check=False,
                )
            except (OSError, subprocess.TimeoutExpired):
                pass

        return _process(
            [*command, "--", image, *argv], root, {**os.environ, **variables}, timeout,
            stdin=stdin, cleanup=cleanup, capture_stderr=network == "none",
        )
