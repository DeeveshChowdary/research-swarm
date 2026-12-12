"""Strict runtime configuration and opt-in cost policy."""

import re
from urllib.parse import urlsplit

from . import demo, objectives
from .model import SUPERVISORS, bounded_int, identifier, object_fields, require, string, strings


def _network(value: str) -> str:
    require(
        bool(re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]*", string(value, "Docker network")))
        and value not in ("none", "host"),
        "Agent networking requires an isolated Docker network",
    )
    return value


def _key_name(value: str) -> None:
    require(bool(re.fullmatch(r"[A-Z_][A-Z0-9_]*", string(value, "key environment variable"))), "Invalid key environment variable")


def load_config(raw: dict, *, fixture: bool, allow_paid: bool) -> dict:
    object_fields(
        raw, set(), {"workers", "supervisors", "primary", "parallelism", "omniroute", "verifier_image",
                     "supervisor_network"},
        "config",
    )
    supplied_supervisors = raw.get("supervisors", {})
    object_fields(supplied_supervisors, set(), set(SUPERVISORS), "supervisors")
    supervisors = {}
    require(fixture or set(supplied_supervisors) == set(SUPERVISORS), "Configure Claude Code and Codex for custom tasks")
    require(not supplied_supervisors or allow_paid, "Native supervisors may incur charges. Use --allow-paid to opt in.")
    for label, agent in supplied_supervisors.items():
        object_fields(agent, {"image", "model", "key_env"}, set(), f"{label} supervisor")
        string(agent["image"], "supervisor image")
        string(agent["model"], "supervisor model")
        _key_name(agent["key_env"])
        supervisors[label] = agent.copy()
    primary = raw.get("primary", "claude")
    require(primary in SUPERVISORS, "primary must be claude or codex")
    parallelism = bounded_int(raw.get("parallelism", 3), 1, 16, "parallelism")
    network = _network(raw.get("supervisor_network", "bridge"))

    workers = raw.get("workers", demo.WORKERS if fixture else [])
    require(isinstance(workers, list) and bool(workers), "Configure at least one worker")
    names = set(SUPERVISORS)
    enabled = []
    for worker in workers:
        object_fields(
            worker, {"id", "capabilities"}, {"priority", "enabled", "route", "cooldown_seconds", "concurrency"},
            "worker",
        )
        name = identifier(worker["id"], "worker ID")
        require(name not in names, f"Duplicate or reserved worker ID: {name}")
        names.add(name)
        caps = strings(worker["capabilities"], "worker capabilities", nonempty=True)
        for cap in caps:
            identifier(cap, "capability")
        bounded_int(worker.get("priority", 0), -100, 100, "worker priority")
        bounded_int(worker.get("cooldown_seconds", 30), 0, 3600, "worker cooldown")
        bounded_int(worker.get("concurrency", 1), 1, 16, "worker concurrency")
        require(type(worker.get("enabled", True)) is bool, "Worker enabled must be boolean")
        if "route" in worker:
            string(worker["route"], "worker route")
        else:
            mock_ids = {item["id"] for item in (*demo.WORKERS, *objectives.WORKERS)}
            require(fixture and name in mock_ids, f"Worker {name} needs a free route")
        if worker.get("enabled", True):
            enabled.append(worker)
    require(bool(enabled), "Enable at least one worker")

    gateway = raw.get("omniroute")
    routes = {worker["route"] for worker in enabled if "route" in worker}
    if routes or gateway is not None:
        object_fields(gateway, {"base_url", "key_env", "free_only", "free_routes", "network", "image"}, set(), "omniroute")
        gateway = gateway.copy()
        require(gateway["free_only"] is True, "OmniRoute must be a dedicated free-only deployment")
        _key_name(gateway["key_env"])
        _network(gateway["network"])
        string(gateway["image"], "OpenHarness image")
        url = urlsplit(string(gateway["base_url"], "OmniRoute base URL"))
        require(
            url.scheme in ("http", "https") and bool(url.hostname) and url.username is None
            and url.path == "/v1" and not url.query and not url.fragment,
            "OmniRoute base URL must be an explicit HTTP(S) endpoint ending in /v1",
        )
        free_routes = strings(gateway["free_routes"], "free routes", nonempty=True)
        for route in free_routes:
            require(
                bool(re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.:/-]{0,127}", route))
                and route.split("/")[0].lower() not in {"auto", "default"},
                f"Set an explicit free-only model or combo, got {route}",
            )
        require(routes <= set(free_routes), "Every enabled worker route must be explicitly allowlisted as free")

    verifier_image = raw.get("verifier_image")
    if verifier_image is not None or supervisors or routes or not fixture:
        string(verifier_image, "verifier_image")
    return {
        "workers": enabled, "supervisors": supervisors, "primary": primary, "parallelism": parallelism,
        "omniroute": gateway, "verifier_image": verifier_image, "supervisor_network": network,
    }


def capabilities(config: dict) -> set[str]:
    return {cap for worker in config["workers"] for cap in worker["capabilities"]}
