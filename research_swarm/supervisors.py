"""Use native CLI authentication without copying tokens into worker workspaces."""

import json
import os
from pathlib import Path

from .model import SwarmError, require
from .runtime import Docker, _process

KEY_NAMES = {"claude": "ANTHROPIC_API_KEY", "codex": "CODEX_API_KEY"}
SESSION_ENV = ("PATH", "HOME", "USER", "LOGNAME", "TMPDIR", "LANG", "LC_ALL", "CODEX_HOME")


def session_env() -> dict[str, str]:
    # In particular, inherited API credentials and alternate provider endpoints are excluded.
    return {name: os.environ[name] for name in SESSION_ENV if name in os.environ}


def auth_status(label: str, config: dict, cwd: Path | None = None) -> dict:
    auth = config.get("auth", "api_key")
    if auth == "api_key":
        return {"auth": auth, "authenticated": None, "credential_configured": bool(os.environ.get(config["key_env"]))}
    command = ["claude", "auth", "status", "--json"] if label == "claude" else ["codex", "login", "status"]
    available = False
    try:
        result = _process(command, cwd or Path.cwd(), session_env(), 15, capture_stderr=True)
        if result.code == 0:
            if label == "claude":
                data = json.loads(result.stdout)
                available = (data.get("loggedIn") is True and data.get("authMethod") == "claude.ai"
                             and data.get("apiProvider", "firstParty") == "firstParty")
            else:
                available = "Logged in using ChatGPT" in result.stdout + result.stderr
    except (SwarmError, ValueError, TypeError, AttributeError):
        pass
    return {"auth": auth, "authenticated": available, "credential_configured": available}


def require_auth(label: str, config: dict, cwd: Path) -> None:
    result = auth_status(label, config, cwd)
    if result["auth"] == "session":
        require(result["authenticated"], f"{label} CLI requires an existing first-party subscription login")
    else:
        require(result["credential_configured"], f"Set the credential environment variable {config['key_env']}")


def command_for(label: str, model: str) -> list[str]:
    if label == "claude":
        return [
            "claude", "-p", "--output-format", "text", "--tools", "", "--strict-mcp-config",
            "--setting-sources", "", "--settings", '{"disableAllHooks":true}', "--disable-slash-commands",
            "--permission-mode", "plan", "--max-turns", "1", "--no-session-persistence", "--model", model,
        ]
    return [
        "codex", "--ask-for-approval", "never", "exec", "--skip-git-repo-check", "--ephemeral",
        "--ignore-user-config", "--sandbox", "read-only", "--disable", "shell_tool", "--disable", "unified_exec",
        "--disable", "plugins", "-c", "mcp_servers={}", "-c", 'web_search="disabled"', "--model", model, "-",
    ]


def failure_reason(result) -> str:
    """Keep supervisor errors useful without copying CLI output or account details into logs."""
    output = "\n".join(line.lower() for line in (result.stdout + "\n" + result.stderr).splitlines()
                       if not line.startswith("WARNING: proceeding, even though we could not create PATH aliases"))
    for label, phrases in (
        ("CLI flag or configuration rejected", ("unexpected argument", "unknown feature", "error parsing", "invalid config")),
        ("model unavailable for this login", ("model is not supported", "model is not available", "does not exist", "model_not_found")),
        ("included usage unavailable", ("usage limit", "rate limit", "insufficient_quota", "quota exceeded")),
        ("session authentication rejected", ("401 unauthorized", "not logged in", "failed to refresh", "token expired")),
        ("remote access forbidden", ("403 forbidden", "status 403")),
        ("CLI local storage inaccessible", ("permission denied", "operation not permitted", "read-only file system")),
        ("remote connection failed", ("connection refused", "failed to connect", "stream disconnected", "transport error",
                                      "error sending request", "connection reset", "timed out")),
    ):
        if any(phrase in output for phrase in phrases):
            return label
    return "no recognized diagnostic"


def generate(label: str, config: dict, docker: Docker, cwd: Path, network: str, prompt: str):
    command = command_for(label, config["model"])
    if label == "claude" and config.get("effort") == "low":
        command.extend(("--effort", "low"))
    if config.get("auth", "api_key") == "session":
        require_auth(label, config, cwd)
        return _process(command, cwd, session_env(), 180, stdin=prompt, capture_stderr=True)
    token = os.environ.get(config["key_env"])
    require(bool(token), f"Set the credential environment variable {config['key_env']}")
    return docker.run(config["image"], command, cwd, 180, stdin=prompt, network=network,
                      env={KEY_NAMES[label]: token})
