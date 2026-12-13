"""Strict runtime configuration and opt-in cost policy."""

import re
from urllib.parse import urlsplit

from . import demo, objectives
from .gateways import HORDE_URL, KINDS, endpoint, exact_id
from .inference import MODE, require_remote_config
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


def require_supervisor_authorization(supervisors, *, allow_paid=False, allow_subscription=False):
    if allow_subscription:
        require(all(agent["auth"] == "session" for agent in supervisors.values()),
                "Included subscription allowance only permits authenticated first-party CLI sessions")
    else:
        require(not supervisors or allow_paid, "Native supervisors require explicit authorization using --allow-subscription or --allow-paid")


def _gateways(raw: dict) -> dict:
    require(isinstance(raw, dict), "gateways must be an object")
    result = {}
    for name, entry in raw.items():
        identifier(name, "gateway name")
        if isinstance(entry, dict) and entry.get("kind") == "managed":
            from .managed import validate_settings

            validate_settings(entry)
            require(name == entry["service"], "Managed provider must use its service name")
            result[name] = entry.copy()
            continue
        horde = isinstance(entry, dict) and entry.get("kind") == "aihorde"
        object_fields(entry, {"kind", "base_url", "free_only", "strict_pinning"}
                      | (set() if horde else {"key_env"}),
                      set() if horde else {"catalog_url", "simulation", "remote_proxy", "worker_runtime", "network", "image",
                                           "single_provider_groups"},
                      "gateway")
        require(entry["kind"] in KINDS, f"Unsupported gateway adapter: {entry['kind']}")
        require(entry["free_only"] is True and entry["strict_pinning"] is True,
                "Require an exclusively free gateway with strict model pinning")
        require(type(entry.get("simulation", False)) is bool, "Gateway simulation must be boolean")
        require(type(entry.get("remote_proxy", False)) is bool, "remote_proxy must be boolean")
        if entry["kind"] == "freellmapi":
            require(entry.get("simulation") is True or entry.get("single_provider_groups") is True,
                    "FreeLLMAPI requires one eligible remote provider per unified group")
        endpoint(entry["base_url"], "Gateway base URL")
        if "catalog_url" in entry:
            endpoint(entry["catalog_url"], "Gateway catalog URL")
        if horde:
            require(entry["base_url"] == HORDE_URL, "Use the official AI Horde endpoint")
        else:
            _key_name(entry["key_env"])
            runtime = entry.get("worker_runtime", "container")
            require(runtime in ("process", "container"), "worker_runtime must be process or container")
            if runtime == "container":
                _network(entry.get("network"))
                string(entry.get("image"), "OpenHarness image")
            else:
                require("image" not in entry and "network" not in entry,
                        "The scoped OpenHarness process uses the dashboard-accessible gateway URL")
        result[name] = entry.copy()
    return result


def load_config(raw: dict, *, fixture: bool, allow_paid: bool, allow_subscription: bool = False,
                supervisor_trial: bool = False) -> dict:
    object_fields(
        raw, set(), {"workers", "supervisors", "primary", "parallelism", "omniroute", "verifier_image",
                     "supervisor_network", "gateways", "primary_gateway", "cross_gateway_failover", "inference_mode"},
        "config",
    )
    supplied_supervisors = raw.get("supervisors", {})
    object_fields(supplied_supervisors, set(), set(SUPERVISORS), "supervisors")
    supervisors = {}
    require(fixture or set(supplied_supervisors) == set(SUPERVISORS), "Configure Claude Code and Codex for custom tasks")
    for label, agent in supplied_supervisors.items():
        object_fields(agent, {"model"}, {"auth", "image", "key_env"}, f"{label} supervisor")
        auth = agent.get("auth", "api_key" if "key_env" in agent else "session")
        require(auth in ("session", "api_key"), "Supervisor auth must be session or api_key")
        exact_id(agent["model"], "supervisor model")
        if auth == "api_key":
            string(agent.get("image"), "supervisor image")
            _key_name(agent.get("key_env"))
        else:
            require("image" not in agent and "key_env" not in agent, "CLI session auth uses the installed CLI")
        supervisors[label] = {**agent, "auth": auth}
    require_supervisor_authorization(supervisors, allow_paid=allow_paid, allow_subscription=allow_subscription)
    primary = raw.get("primary", "claude")
    require(primary in SUPERVISORS, "primary must be claude or codex")
    parallelism = bounded_int(raw.get("parallelism", 3), 1, 100, "parallelism")
    network = _network(raw.get("supervisor_network", "bridge"))
    gateways = _gateways(raw.get("gateways", {}))
    require(not gateways or raw.get("omniroute") is None, "Use gateways in place of the legacy omniroute setting")
    default_gateway = next((name for name, gateway in gateways.items() if gateway["kind"] == "omniroute"), None)
    primary_gateway = raw.get("primary_gateway", default_gateway or next(iter(gateways), None))
    require(primary_gateway in gateways if gateways else primary_gateway is None, "Unknown primary gateway")
    cross_gateway = raw.get("cross_gateway_failover", False)
    require(type(cross_gateway) is bool, "cross_gateway_failover must be boolean")

    workers = raw.get("workers", demo.WORKERS if fixture else [])
    require(isinstance(workers, list) and bool(workers), "Configure at least one worker")
    names = set(SUPERVISORS)
    enabled = []
    for worker in workers:
        object_fields(
            worker, {"id", "capabilities"}, {"priority", "enabled", "route", "cooldown_seconds", "concurrency",
                                             "gateway", "provider", "model", "cost", "context_limit", "rpm", "rpd",
                                             "provider_alias", "catalog_id", "provider_concurrency",
                                             "provider_rpm", "provider_rpd"},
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
        bounded_int(worker.get("concurrency", 1), 1, 100, "worker concurrency")
        bounded_int(worker.get("provider_concurrency", 1), 1, 100, "provider concurrency")
        require(type(worker.get("enabled", True)) is bool, "Worker enabled must be boolean")
        if "gateway" in worker:
            require(worker["gateway"] in gateways, f"Unknown gateway for worker {name}")
            exact_id(worker.get("model"), "provider model ID")
            route = exact_id(worker.get("route"), "catalog route")
            provider = identifier(worker.get("provider"), "provider ID")
            if "provider_alias" in worker:
                identifier(worker["provider_alias"], "provider attribution alias")
            if "catalog_id" in worker:
                exact_id(worker["catalog_id"], "catalog model ID")
            require(worker.get("cost") == "free", f"Worker {name} must have an explicit free cost restriction")
            kind = gateways[worker["gateway"]]["kind"]
            if kind == "omniroute":
                require(route == f"{provider}/{worker['model']}", "OmniRoute expects a provider-qualified model ID")
            if kind == "aihorde":
                require(fixture and provider == "aihorde" and route == worker["model"] and caps in (["math"], ["coding"], ["research"])
                        and worker.get("provider_concurrency", 1) == 1, "AI Horde supports the public fixed math trial")
            if kind == "managed":
                from .managed import CAPABILITIES, worker_for

                expected = worker_for(worker["gateway"], worker["route"], caps)
                require(worker == expected and set(caps) <= (set(CAPABILITIES) | {"coding"}),
                        "Managed worker assignments and limits are fixed")
            for key, maximum in (("context_limit", 10000000), ("rpm", 100000), ("rpd", 10000000),
                                 ("provider_rpm", 100000), ("provider_rpd", 10000000)):
                if key in worker:
                    bounded_int(worker[key], 1, maximum, key)
        elif "route" in worker:
            require(not gateways, "Every live worker must specify its exact gateway, provider, and model")
            string(worker["route"], "worker route")
        else:
            mock_ids = {item["id"] for item in (*demo.WORKERS, *objectives.WORKERS)}
            require(fixture and name in mock_ids, f"Worker {name} needs a free route")
        if worker.get("enabled", True):
            enabled.append(worker)
    require(bool(enabled), "Enable at least one worker")
    provider_limits = {}
    for worker in enabled:
        if "provider" not in worker:
            continue
        limits = provider_limits.setdefault(worker["provider"], {})
        for key in ("provider_concurrency", "provider_rpm", "provider_rpd"):
            ceiling = worker.get(key, 1 if key == "provider_concurrency" else None)
            if ceiling is not None:
                limits[key] = min(ceiling, limits.get(key, ceiling))
    enabled = [{**worker, **provider_limits.get(worker.get("provider"), {})} for worker in enabled]

    gateway = raw.get("omniroute")
    routes = {worker["route"] for worker in enabled if "route" in worker and "gateway" not in worker}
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
    if verifier_image is not None or (supervisors and not supervisor_trial) or routes or any(
        gateway["kind"] not in ("aihorde", "managed") for gateway in gateways.values()
    ) or not fixture:
        string(verifier_image, "verifier_image")
    config = {
        "inference_mode": raw.get("inference_mode", MODE),
        "workers": enabled, "supervisors": supervisors, "primary": primary, "parallelism": parallelism,
        "omniroute": gateway, "verifier_image": verifier_image, "supervisor_network": network,
        "gateways": gateways, "primary_gateway": primary_gateway, "cross_gateway_failover": cross_gateway,
    }
    require_remote_config(config)
    return config


def capabilities(config: dict) -> set[str]:
    return {cap for worker in config["workers"] for cap in worker["capabilities"]}
