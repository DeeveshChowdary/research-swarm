"""Strict, individually attributed OpenAI-compatible gateway requests."""

import json
import os
import re
import threading
import time
import uuid
from email.utils import parsedate_to_datetime
from typing import Callable
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

from .inference import require_remote_proxy, require_remote_target
from .model import SwarmError, Unavailable, canonical, finite_number, require, string

KINDS = ("omniroute", "freellmapi", "aihorde")
HORDE_URL = "https://oai.stablehorde.net/v1"
MAX_RESPONSE = 4 * 1024 * 1024
FORBIDDEN = {"auto", "default", "fusion", "router", "any"}
RATE_HEADERS = {
    "x-ratelimit-limit-requests", "x-ratelimit-remaining-requests", "x-ratelimit-reset-requests",
    "x-ratelimit-limit-tokens", "x-ratelimit-remaining-tokens", "x-ratelimit-reset-tokens",
}
_credentials = {}
_credentials_lock = threading.Lock()


def _credential_key(settings: dict) -> tuple:
    return settings["kind"], settings["base_url"], settings.get("catalog_url"), settings["key_env"]


def set_gateway_token(settings: dict, token: str | None) -> None:
    with _credentials_lock:
        key = _credential_key(settings)
        if token is None:
            _credentials.pop(key, None)
        else:
            _credentials[key] = token, uuid.uuid4().hex


def gateway_token(settings: dict) -> str | None:
    with _credentials_lock:
        credential = _credentials.get(_credential_key(settings))
        return credential[0] if credential else os.environ.get(settings["key_env"])


def credential_version(settings: dict) -> str | None:
    if "key_env" not in settings:
        return None
    with _credentials_lock:
        credential = _credentials.get(_credential_key(settings))
        return credential[1] if credential else None


def endpoint(value: str, name: str) -> str:
    url = urlsplit(string(value, name))
    require(
        url.scheme in ("http", "https") and bool(url.hostname) and url.username is None
        and url.path == "/v1" and not url.query and not url.fragment,
        f"{name} must be an HTTP(S) URL ending in /v1",
    )
    return value


def exact_id(value: str, name: str) -> str:
    string(value, name)
    require(
        bool(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:/@+-]{0,190}", value))
        and not FORBIDDEN.intersection(segment.lower() for segment in value.split("/")),
        f"{name} must be an explicit model identity",
    )
    return value


def identity(worker: dict) -> tuple[str, str]:
    return worker["provider"], worker["model"]


def assignment(worker: dict) -> dict | None:
    if "gateway" not in worker:
        return None
    return {key: worker[key] for key in ("gateway", "provider", "model", "route")}


def positive_price(value) -> bool:
    try:
        amount = float(value)
    except (ValueError, TypeError, OverflowError):
        return False
    return finite_number(amount) and amount > 0


def price_conflict(row: dict) -> bool:
    pricing = row.get("pricing")
    return row.get("is_free") is False or (
        isinstance(pricing, dict) and any(positive_price(pricing.get(key))
                                         for key in ("prompt", "completion", "input", "output", "request"))
    )


def retry_delay(raw: str | None) -> int:
    if not raw:
        return 0
    try:
        if raw.isdecimal():
            return min(86400, int(raw))
        return max(0, min(86400, int(parsedate_to_datetime(raw).timestamp() - time.time())))
    except (ValueError, TypeError, OverflowError):
        return 0


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, request, fp, code, message, headers, url):
        return None


class Gateway:
    def __init__(self, settings: dict, *, token: str | None = None, catalog: bool = False):
        self.settings = settings
        self.base = settings.get("catalog_url", settings["base_url"]) if catalog else settings["base_url"]
        require_remote_proxy(settings, self.base)
        self.token = token if token is not None else gateway_token(settings)
        self.opener = build_opener(ProxyHandler({}), NoRedirect())
        self.checked_routes: set[str] = set()

    def _request(self, resource: str, body: dict | None = None, headers: dict | None = None):
        require(bool(self.token), "Gateway credential is missing")
        return self._http(resource, body, {"Authorization": "Bearer " + self.token, **(headers or {})})

    def _http(self, resource: str, body: dict | None, headers: dict, *, timeout=25):
        request = Request(self.base + resource, data=None if body is None else canonical(body).encode(), headers={
            "Accept": "application/json", "Content-Type": "application/json", **headers,
        })
        try:
            with self.opener.open(request, timeout=timeout if body else 8) as response:
                raw = response.read(MAX_RESPONSE + 1)
                require(len(raw) <= MAX_RESPONSE, "Gateway response exceeded the size limit")
                return json.loads(raw), response.headers
        except HTTPError:
            raise
        except (URLError, OSError) as exc:
            raise Unavailable("Gateway connection failed") from exc
        except (ValueError, UnicodeError) as exc:
            raise SwarmError("Gateway returned invalid JSON") from exc

    def catalog(self) -> dict:
        try:
            body, _ = self._request("/models")
        except HTTPError as exc:
            exc.close()
            raise SwarmError(f"Gateway catalog returned HTTP {exc.code}") from exc
        require(isinstance(body, dict) and isinstance(body.get("data"), list), "Invalid gateway catalog")
        entries = {}
        for item in body["data"]:
            if isinstance(item, dict) and isinstance(item.get("id"), str):
                entries[item["id"]] = item
        return entries

    def advertised(self, worker: dict, row: dict) -> bool:
        return row.get("available") is not False

    def route(self, worker: dict) -> str:
        return "/chat/completions"

    def provenance(self, worker: dict, payload: dict, headers) -> dict:
        raise NotImplementedError

    def chat(self, worker: dict, body: dict, audit: Callable[[dict], None]) -> dict:
        require(self.settings.get("free_only") is True and self.settings.get("strict_pinning") is True,
                "Gateway must be configured for strict, exclusively free routing")
        require(worker.get("cost") == "free", "Model is not explicitly authorized as free")
        require_remote_target(worker["provider"], worker["model"], worker["route"])
        expected = assignment(worker)
        details = {**expected, "observed": None, "status": "failed", "quota": {}}
        try:
            if worker["route"] not in self.checked_routes:
                row = self.catalog().get(worker.get("catalog_id", worker["route"]))
                require(row is not None and self.advertised(worker, row), self.admission_error())
                require(not price_conflict(row), "Gateway catalog reports an incompatible price")
                self.checked_routes.add(worker["route"])
            try:
                result, headers = self._request(
                    self.route(worker), {**body, "model": worker["route"], "stream": False},
                    {"Cache-Control": "no-cache, no-store", **self.request_headers()},
                )
            except HTTPError as exc:
                with exc:
                    details["quota"] = self.quota(exc.headers)
                    details["http_status"] = exc.code
                    if exc.code in (408, 429, 500, 502, 503, 504, 529):
                        details["status"] = "unavailable"
                        raise Unavailable(f"Gateway returned HTTP {exc.code}") from exc
                    raise SwarmError(f"Gateway returned HTTP {exc.code}") from exc
            details["quota"] = self.quota(headers)
            require(isinstance(result, dict), "Invalid chat response")
            observed = self.provenance(worker, result, headers)
            details["observed"] = observed
            require(
                observed["provider"] == worker["provider"] and observed["model"] == worker["model"],
                "Gateway response did not verify the pinned provider/model",
            )
            require(observed.get("fallback_attempts", 0) == 0, "Gateway attempted an unapproved fallback")
            require(not positive_price(headers.get("X-OmniRoute-Response-Cost")),
                    "Gateway reports a nonzero estimated cost")
            require(headers.get("X-OmniRoute-Cache-Hit") != "true", "Cached responses cannot verify model readiness")
            require(isinstance(result.get("choices"), list) and bool(result["choices"]), "Gateway returned no completion")
            if isinstance(result.get("usage"), dict):
                details["usage"] = {key: result["usage"][key] for key in ("prompt_tokens", "completion_tokens", "total_tokens")
                                    if type(result["usage"].get(key)) is int and result["usage"][key] >= 0}
            details["status"] = "passed"
            return result
        except Unavailable:
            details["status"] = "unavailable"
            raise
        except SwarmError as exc:
            details["error"] = str(exc)
            raise
        finally:
            audit(details)

    def admission_error(self) -> str:
        return "Pinned model is not available in the gateway catalog"

    def request_headers(self) -> dict:
        return {}

    @staticmethod
    def quota(headers) -> dict:
        result = {}
        for header in RATE_HEADERS:
            raw = headers.get(header)
            if raw and re.fullmatch(r"[0-9.msMShHdD]+", raw):
                result[header.removeprefix("x-ratelimit-").replace("-", "_")] = raw
        delay = retry_delay(headers.get("Retry-After"))
        if delay:
            result["retry_after"] = delay
        return result


class OmniRoute(Gateway):
    def route(self, worker: dict) -> str:
        return "/providers/" + quote(worker["provider"], safe="") + "/chat/completions"

    def request_headers(self) -> dict:
        return {"x-omniroute-allow-cross-version-fallback": "false"}

    def provenance(self, worker: dict, payload: dict, headers) -> dict:
        reported = payload.get("model")
        # OmniRoute can echo request aliases into the body. Its dispatch headers carry the actual identity.
        wire_provider = headers.get("X-OmniRoute-Provider")
        provider = worker["provider"] if wire_provider in (worker["provider"], worker.get("provider_alias", "")) else wire_provider
        model = headers.get("X-OmniRoute-Model")
        if model in (worker["route"], f"{wire_provider}/{worker['model']}"):
            model = worker["model"]
        fallback = headers.get("X-OmniRoute-Fallback-Attempts", "0")
        return {"provider": provider, "model": model, "reported_provider": wire_provider,
                "reported_model": reported, "fallback_attempts": int(fallback) if fallback.isdecimal() else 0}


class FreeLLMAPI(Gateway):
    def __init__(self, settings: dict, **kwargs):
        require(settings.get("single_provider_groups") is True or settings.get("simulation") is True,
                "FreeLLMAPI requires one eligible remote provider per approved unified model group")
        super().__init__(settings, **kwargs)

    def advertised(self, worker: dict, row: dict) -> bool:
        # Grouped IDs use the upstream strict in-group path. Ungrouped pins are preferences.
        return row.get("available") is True and row.get("owned_by") == "freellmapi"

    def request_headers(self) -> dict:
        return {"X-FreeLLM-Cache": "bypass"}

    def provenance(self, worker: dict, payload: dict, headers) -> dict:
        route = headers.get("X-Routed-Via", "")
        provider, _, model = route.partition("/")
        return {"provider": provider or None, "model": model or None, "reported_model": payload.get("model")}

    def admission_error(self) -> str:
        return "FreeLLMAPI requires an available unified model group"


class AIHorde(Gateway):
    """Official anonymous hosted API for the fixed public math trial."""

    def __init__(self, settings: dict, **kwargs):
        require(settings["base_url"] == HORDE_URL and not settings.get("catalog_url"),
                "AI Horde uses its documented HTTPS endpoint")
        super().__init__(settings, token="unused")

    def _request(self, resource, body=None, headers=None):
        if body is not None:
            from .remote_trial import PUBLIC_PROMPTS

            require(body.get("messages") in PUBLIC_PROMPTS, "AI Horde anonymous requests accept fixed public prompts only")
            require(body.keys() <= {"messages", "max_tokens", "temperature", "model", "stream"}
                    and body.get("max_tokens") == 32, "Invalid anonymous trial request")
        return self._http(resource, body, {}, timeout=90)

    def advertised(self, worker, row):
        return row.get("owned_by") == "aihorde" and super().advertised(worker, row)

    def provenance(self, worker, payload, headers):
        return {"provider": "aihorde", "model": payload.get("model")}


class KiloCatalog(Gateway):
    """Anonymous metadata for Kilo's official explicitly free routes."""

    def __init__(self):
        super().__init__({"base_url": "https://ai-gateway.kilo.ai/api/v1"}, token="unused")

    def _request(self, resource, body=None, headers=None):
        require(resource == "/models" and body is None, "Kilo discovery supports catalog requests only")
        return self._http(resource, None, {})

    def catalog(self) -> dict:
        return {name: row for name, row in super().catalog().items()
                if name.endswith(":free") and not price_conflict(row)
                and isinstance(row.get("pricing"), dict)
                and row["pricing"].get("prompt") in ("0", 0)
                and row["pricing"].get("completion") in ("0", 0)}


def adapter(settings: dict, **kwargs) -> Gateway:
    return {"omniroute": OmniRoute, "freellmapi": FreeLLMAPI, "aihorde": AIHorde}[settings["kind"]](settings, **kwargs)
