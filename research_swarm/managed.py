"""Provider-managed, strictly free hosted API routes. No local model runtime."""

import re
import time
from urllib.error import HTTPError

from .gateways import Gateway, credential_version, exact_id, price_conflict
from .inference import require_remote_target
from .model import SwarmError, digest, require

# Explicit free-plan model IDs for endpoints that also sell inference. Catalog
# availability still has to be proven with the connected user's scoped key.
SERVICES = {
    "kilo-gateway": {"url": "https://ai-gateway.kilo.ai/api/v1", "anonymous": True, "rpm": 24, "rpd": 180},
    "ovh-ai-endpoints": {"url": "https://oai.endpoints.kepler.ai.cloud.ovh.net/v1", "anonymous": True, "model_rpm": 2},
    "pollinations": {"url": "https://text.pollinations.ai/openai/v1", "anonymous": True, "rpm": 2, "rpd": 20},
    "groq": {"url": "https://api.groq.com/openai/v1", "rpm": 8, "rpd": 100,
             "models": ("llama-3.1-8b-instant", "llama-3.3-70b-versatile", "openai/gpt-oss-20b",
                        "openai/gpt-oss-120b", "qwen/qwen3-32b")},
    "gemini": {"url": "https://generativelanguage.googleapis.com/v1beta/openai", "rpm": 4, "rpd": 30,
               "models": ("gemini-2.5-flash", "gemini-2.5-flash-lite", "gemini-3-flash-preview",
                          "gemini-3.1-flash-lite")},
    "openrouter": {"url": "https://openrouter.ai/api/v1", "rpm": 8, "rpd": 45},
    "routeway": {"url": "https://api.routeway.ai/v1", "rpm": 8, "rpd": 150},
    "requesty": {"url": "https://router.requesty.ai/v1", "rpm": 10, "rpd": 180,
                 "models": ("nvidia/nemotron-3-ultra-550b-a55b", "nvidia/nemotron-3-super-120b-a12b",
                            "nvidia/nemotron-3-nano-30b-a3b", "nvidia/nemotron-3-nano-omni-30b-a3b-reasoning",
                            "poolside/laguna-xs.2", "poolside/laguna-m.1", "google/gemma-4-31b-it",
                            "mistral/leanstral-1-5", "nvidia/nemotron-3.5-lightning-30b-a3b",
                            "nvidia/muse-glimmer-30b", "novita/ling-3.1-flash", "novita/inclusionai/ling-3.0-tiny")},
    "zai": {"url": "https://api.z.ai/api/paas/v4", "rpm": 4, "rpd": 30,
            "models": ("glm-4.7-flash", "glm-4.5-flash", "glm-4.6v-flash")},
    "cohere": {"url": "https://api.cohere.ai/compatibility/v1", "rpm": 5, "rpd": 30,
               "models": ("command-a-03-2025", "command-r-08-2024", "command-r-plus-08-2024",
                          "command-r7b-12-2024")},
    "cloudflare-ai": {"url": "https://api.cloudflare.com/client/v4/accounts/{account}/ai/v1", "rpm": 5, "rpd": 20,
                      "models": ("@cf/meta/llama-3.1-8b-instruct-fast", "@cf/meta/llama-3.3-70b-instruct-fp8-fast",
                                 "@cf/qwen/qwen3-30b-a3b-fp8", "@cf/openai/gpt-oss-20b")},
}
CAPABILITIES = ["research", "evaluation", "writing", "math"]
MAX_MODELS = 32
BENCHMARK_PROMPT = ('Write two plain Markdown lines with no code fence. On line one write "# Research". '
                    "On line two write the result of 17 + 25 as digits only.")
BENCHMARK_VERSION = 2


def settings(service: str, account: str = "") -> dict:
    require(service in SERVICES, "Unsupported managed provider")
    policy = SERVICES[service]
    if "{account}" in policy["url"]:
        require(bool(re.fullmatch(r"[0-9a-fA-F]{32}", account)), "Enter the Cloudflare account ID")
    else:
        require(not account, "This provider needs only an API key")
    result = {"kind": "managed", "service": service, "base_url": policy["url"].format(account=account.lower()),
              "free_only": True, "strict_pinning": True}
    if not policy.get("anonymous"):
        result["key_env"] = "SWARM_MANAGED_" + service.replace("-", "_").upper()
    return result


def validate_settings(value: dict) -> None:
    require(isinstance(value.get("service"), str) and isinstance(value.get("base_url"), str),
            "Managed provider must be named and have a fixed HTTPS URL")
    match = re.fullmatch(r"https://api\.cloudflare\.com/client/v4/accounts/([a-f0-9]{32})/ai/v1", value["base_url"])
    require(value == settings(value["service"], match[1] if match else ""),
            "Managed provider URLs and routing policy are fixed")


def zero_price(row: dict) -> bool:
    pricing = row.get("pricing")
    return (isinstance(pricing, dict) and "prompt" in pricing and "completion" in pricing
            and all(str(pricing[key]) in ("0", "0.0", "0.00", "0.000000")
                    for key in ("prompt", "completion")) and not price_conflict(row))


def allowed(service: str, name: str, row: dict) -> bool:
    try:
        exact_id(name.removeprefix("@"), "Hosted model")
        require_remote_target(service, name, name)
    except SwarmError:
        return False
    if row.get("available") is False or row.get("active") is False:
        return False
    if service == "ovh-ai-endpoints":
        # These are the paid account list prices on OVH's shared catalog. This
        # adapter never sends credentials and can only use the documented
        # anonymous allowance.
        return (type(row.get("max_completion_tokens")) is int and row["max_completion_tokens"] > 0
                and not any(part in name.lower() for part in ("guard", "embed", "whisper", "tts", "translate", "summarise")))
    if price_conflict(row):
        return False
    if service in ("openrouter", "kilo-gateway", "routeway"):
        return name.endswith(":free") and not name.startswith(("openrouter/", "kilo-auto/")) and zero_price(row)
    if service == "pollinations":
        return name == "openai-fast" and row.get("tier") == "anonymous"
    if service == "requesty" and not zero_price(row):
        return False
    return name in SERVICES[service]["models"]


class Managed(Gateway):
    def __init__(self, config: dict, **kwargs):
        validate_settings(config)
        self.service = config["service"]
        self.policy = SERVICES[self.service]
        self.anonymous = self.policy.get("anonymous", False)
        super().__init__(config, token="unused" if self.anonymous else None)

    def _request(self, resource, body=None, headers=None):
        if self.anonymous:
            return self._http(resource, body, {}, timeout=40)
        require(credential_version(self.settings) is not None, "Authorize a dedicated free-only provider key first")
        if body is not None and self.service == "openrouter":
            body = {**body, "provider": {"allow_fallbacks": False}}
        return super()._request(resource, body, headers)

    def catalog(self) -> dict:
        # Cloudflare's account endpoint advertises its AI model inventory through
        # Models Search. Only the exact free-eligible allowlist may be enrolled.
        if self.service == "pollinations":
            # The official Classic catalog lists the anonymous route by name.
            base = self.base
            self.base = base.removesuffix("/openai/v1")
            try:
                body, _ = self._request("/models")
            except HTTPError as exc:
                exc.close()
                raise SwarmError(f"Gateway catalog returned HTTP {exc.code}") from exc
            finally:
                self.base = base
            require(isinstance(body, list), "Invalid Pollinations Classic catalog")
            result = {row["name"]: row for row in body if isinstance(row, dict) and isinstance(row.get("name"), str)}
        elif self.service == "cloudflare-ai":
            url = self.base.removesuffix("/v1")
            if not credential_version(self.settings):
                raise SwarmError("Authorize a Workers Free API token first")
            # The OpenAI-compatible account catalog is not required here. Query
            # the documented account model lookup without issuing inference.
            self.base = url
            try:
                body, _ = self._request("/models/search?task=Text%20Generation&per_page=100")
            except HTTPError as exc:
                exc.close()
                raise SwarmError(f"Gateway catalog returned HTTP {exc.code}") from exc
            finally:
                self.base = url + "/v1"
            rows = body.get("result") if isinstance(body, dict) else None
            require(isinstance(rows, list), "Invalid Cloudflare model response")
            result = {row["name"]: row for row in rows if isinstance(row, dict) and isinstance(row.get("name"), str)}
        else:
            result = super().catalog()
        if self.service == "gemini":
            result = {name.removeprefix("models/"): row for name, row in result.items()}
        return {name: row for name, row in result.items() if allowed(self.service, name, row)}

    def advertised(self, worker, row):
        return worker["provider"] == self.service and worker["model"] == reported_name(self.service, worker["route"]) and allowed(
            self.service, worker["route"], row)

    def catalog_price_conflict(self, row):
        return self.service != "ovh-ai-endpoints" and super().catalog_price_conflict(row)

    def provenance(self, worker, payload, headers):
        model = payload.get("model")
        if self.service == "gemini" and isinstance(model, str):
            model = model.removeprefix("models/")
        resolved = headers.get("X-Kilo-Resolved-Model") if self.service == "kilo-gateway" else None
        require(not resolved or resolved == worker["model"], "Gateway reported an unapproved resolved model")
        usage = payload.get("usage")
        if isinstance(usage, dict):
            cost_details = usage.get("cost_details")
            require(usage.get("is_byok") is not True and not price_conflict({"pricing": {"request": usage.get("cost")}})
                    and not price_conflict({"pricing": {"request": cost_details.get("upstream_inference_cost")
                                                       if isinstance(cost_details, dict) else None}}),
                    "Provider reported billable usage")
        return {"provider": self.service, "model": model,
                "reported_provider": payload.get("provider") if isinstance(payload.get("provider"), str) else None}


def reported_name(service: str, route: str) -> str:
    return "gpt-6-luna-classic" if service == "pollinations" and route == "openai-fast" else route


def worker_for(service: str, name: str, capabilities=None) -> dict:
    policy = SERVICES[service]
    limits = {out: policy[key] for key, out in (("rpm", "provider_rpm"), ("rpd", "provider_rpd"),
                                               ("model_rpm", "rpm")) if key in policy}
    return {"id": "api-" + digest([service, name])[:20], "gateway": service, "provider": service, "model": reported_name(service, name),
            "route": name, "cost": "free", "capabilities": CAPABILITIES[:] if capabilities is None else capabilities,
            "provider_concurrency": 1, **limits}


def measured_capabilities(probe: dict) -> list[str]:
    return ([item for item in CAPABILITIES if item != "math" and probe["checks"].get("document_format")]
            + (["math"] if probe["checks"].get("exact_answer") else []))


def completion(client: Gateway, worker: dict, messages: list, audit, *, tokens: int = 512) -> str:
    result = client.chat(worker, {"messages": messages, "max_tokens": tokens}, audit)
    choice = result["choices"][0]
    message = choice.get("message") if isinstance(choice, dict) else None
    value = message.get("content") if isinstance(message, dict) else None
    require(isinstance(value, str) and bool(value.strip()), "Provider returned no usable text")
    return value.strip()


def benchmark(store, config, workers, *, force=False):
    from .pool import PROBE_TTL, scope

    existing = store.benchmarks()
    client = Managed(config)
    # Reconfirm the current free catalog for each scan before issuing inference.
    for worker in workers:
        target = scope(worker, config)
        prior = existing.get(target)
        if (not force and prior and prior.get("version") == BENCHMARK_VERSION
                and time.time() - prior["tested"] < (PROBE_TTL if all(prior["checks"].values()) else 900)):
            continue
        reservation = store.reserve_model(worker, 1)
        if reservation is None:
            continue
        calls, errors = [], {}
        checks = {"exact_answer": False, "document_format": False}
        try:
            value = completion(client, worker, [{"role": "user", "content": BENCHMARK_PROMPT}], calls.append, tokens=768)
            lines = [line.strip() for line in value.splitlines() if line.strip()]
            checks["exact_answer"] = bool(re.fullmatch(r"42\.?", lines[-1]))
            checks["document_format"] = len(lines) > 1 and lines[0] == "# Research"
            errors = {field: "Completion did not meet the independent contract" for field, ok in checks.items() if not ok}
        except SwarmError as exc:
            errors["completion"] = str(exc)
        finally:
            retry = max((call["quota"].get("retry_after", 0) for call in calls), default=0)
            store.finish_model(reservation[0], len(calls), retry)
        store.save_benchmark(target, {"version": BENCHMARK_VERSION, "tested": time.time(),
                                     "checks": checks, "errors": errors, "calls": calls})
