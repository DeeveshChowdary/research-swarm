"""Discovery, benchmark admission and capacity for official hosted providers."""

import time
from collections import Counter
from contextlib import closing

from . import managed, remote_trial
from .gateways import adapter, credential_version
from .model import SwarmError
from .pool import PROBE_TTL, scope
from .runtime import worker_capacity
from .store import Store


def scan(root, name, settings, *, force=False):
    with closing(Store(root)) as store:
        try:
            rows = adapter(settings).catalog()
            workers = (remote_trial.horde_workers(rows) if name == "aihorde" else
                       [managed.worker_for(name, model) for model in rows][:managed.MAX_MODELS])
            result = {"checked": time.time(), "connected": True, "models": list(rows), "workers": workers,
                      "error": None, "credential_version": credential_version(settings)}
            store.save_setting("managed:" + name, result)
            if name == "aihorde":
                remote_trial.benchmark(store, workers, force=force)
            else:
                managed.benchmark(store, settings, workers, force=force)
        except (SwarmError, OSError) as exc:
            store.save_setting("managed:" + name, {"checked": time.time(), "connected": False, "models": [],
                                                    "workers": [], "error": str(exc),
                                                    "credential_version": credential_version(settings)})


def snapshot(store, name, settings):
    row = store.setting("managed:" + name) or {}
    if row.get("credential_version") != credential_version(settings):
        return {}
    return row


def configuration(store, settings, *, public=False, limit=10):
    workers = []
    gateways = {}
    measured = store.benchmarks()
    for name, config in settings.items():
        if (name == "aihorde" and not public) or (public and "key_env" in config):
            continue
        state = snapshot(store, name, config)
        if not state.get("connected"):
            continue
        for worker in state["workers"]:
            probe = measured.get(scope(worker, config))
            if not probe or time.time() - probe["tested"] >= PROBE_TTL:
                continue
            measured_caps = worker["capabilities"] if name == "aihorde" and all(probe["checks"].values()) else (
                managed.measured_capabilities(probe) if name != "aihorde" else [])
            caps = [cap for cap in measured_caps if (cap == "math") == public]
            if caps:
                workers.append({**worker, "capabilities": caps})
                gateways[name] = config
    return {"workers": workers, "gateways": gateways, "cross_gateway_failover": True,
            "inference_mode": "remote_only", "parallelism": limit}


def canonical_model(model):
    plain = model.removeprefix("koboldcpp/").removesuffix(":free")
    aliases = {"openai/gpt-oss-20b": "gpt-oss-20b", "openai/gpt-oss-120b": "gpt-oss-120b",
               "meta-llama-3_3-70b-instruct": "llama-3.3-70b-instruct",
               "meta-llama/llama-3.3-70b-instruct": "llama-3.3-70b-instruct",
               "llama-3.3-70b-versatile": "llama-3.3-70b-instruct"}
    return aliases.get(plain.casefold(), plain.casefold())


def capacity(store, ready):
    # A duplicated gateway for the same provider/model shares the physical and
    # request slots. Separately reachable providers retain independent capacity.
    eligible = {}
    rates = {}
    models = set()
    seen_pairs = set()
    for worker in ready:
        pair = worker["provider"], worker["model"]
        if pair in seen_pairs:
            continue
        seen_pairs.add(pair)
        available = store.available_model_slots(worker)
        if not available:
            continue
        model_slots, provider_slots = available
        models.add(canonical_model(worker["model"]))
        eligible[pair[0]] = eligible.get(pair[0], 0) + model_slots
        rates[pair[0]] = min(rates.get(pair[0], provider_slots), provider_slots)
    by_provider = {name: min(slots, rates[name]) for name, slots in eligible.items()}
    return {"distinct_models": len(models), "available_worker_slots": min(worker_capacity(100), sum(by_provider.values())),
            "providers": by_provider}


def measured_view(store, settings, extra=()):
    measured = store.benchmarks()
    providers, ready, models = {}, [], {}
    for worker in extra:
        if store.available_model_slots(worker):
            ready.append(worker)
            models.setdefault(canonical_model(worker["model"]), []).append(
                {key: worker[key] for key in ("gateway", "provider", "model", "route")})
    for name, config in settings.items():
        item = snapshot(store, name, config)
        claimed = item.get("models", [])
        routes = []
        for worker in item.get("workers", []):
            probe = measured.get(scope(worker, config))
            fresh = probe and time.time() - probe["tested"] < PROBE_TTL
            status = "benchmarking" if not fresh else "benchmark-failed"
            caps = ((worker["capabilities"] if all(probe["checks"].values()) else []) if name == "aihorde"
                    else managed.measured_capabilities(probe)) if fresh else []
            if caps:
                status = "ready" if store.available_model_slots(worker) else "quota-or-slot-limited"
                if status == "ready":
                    ready.append(worker)
            row = {"model": worker["model"], "route": worker["route"], "provider": name, "gateway": name, "status": status,
                   "benchmark": probe, "quota": store.model_quota(worker), "capabilities": caps}
            routes.append(row)
            if status in ("ready", "quota-or-slot-limited"):
                models.setdefault(canonical_model(worker["model"]), []).append(row)
        providers[name] = {"connected": item.get("connected"), "checked": item.get("checked"),
                           "error": item.get("error"), "models": claimed, "routes": routes,
                           "ready": sum(row["status"] == "ready" for row in routes)}
    return {"providers": providers, "models": models,
            "capacity": {**capacity(store, ready), "verified_models": len(models)}}
