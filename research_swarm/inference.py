"""Backend policy for hosted inference and the trusted API-proxy boundary."""

import ipaddress
import re
from urllib.parse import urlsplit

from .model import require

MODE = "remote_only"
LOCAL_RUNTIME = re.compile(
    r"(^|[/:._@-])(ollama(?:-cloud)?|llama[._-]?cpp|vllm|lm[._-]?studio|mlx|localai|"
    r"jan|koboldcpp|text-generation-webui|tabby|sglang|llamafile)(?=$|[/:._@-])", re.I,
)
LOCAL_WEIGHTS = re.compile(r"\.(?:gguf|safetensors|ckpt|ggml|pth|onnx)(?:$|[/:@])", re.I)
LOCAL_PORTS = {11434, 1234, 39281, 5001}


def require_remote_model(*identities: str) -> None:
    require(all(not LOCAL_RUNTIME.search(value) and not LOCAL_WEIGHTS.search(value)
                for value in identities), "Remote-only inference rejects local runtimes and model files")


def require_remote_target(provider: str, model: str, route: str) -> None:
    # The official Horde catalog uses this namespace for its remotely hosted volunteer workers.
    if provider == "aihorde":
        model, route = model.removeprefix("koboldcpp/"), route.removeprefix("koboldcpp/")
    require_remote_model(provider, model, route)


def require_remote_proxy(settings: dict, url: str) -> None:
    address = urlsplit(url)
    host = (address.hostname or "").lower().rstrip(".")
    require_remote_model(host)
    try:
        port = address.port
    except ValueError:
        require(False, "Invalid gateway port")
    require(port not in LOCAL_PORTS, "Remote-only inference rejects local model server ports")
    try:
        local_address = not ipaddress.ip_address(host).is_global
    except ValueError:
        local_address = "." not in host or host.endswith((".localhost", ".local", ".internal"))
    if local_address or address.scheme != "https":
        require(settings.get("remote_proxy") is True or settings.get("simulation") is True,
                "Local or plaintext endpoints require an explicitly trusted remote API proxy")


def require_remote_config(config: dict) -> None:
    require(config.get("inference_mode", MODE) == MODE, "inference_mode must be remote_only")
    for settings in config.get("gateways", {}).values():
        require(settings["kind"] in ("omniroute", "freellmapi", "aihorde", "managed"), "Unknown remote gateway adapter")
        if settings["kind"] == "managed":
            from .managed import validate_settings

            validate_settings(settings)
        require_remote_proxy(settings, settings["base_url"])
        if settings.get("catalog_url"):
            require_remote_proxy(settings, settings["catalog_url"])
    for worker in config["workers"]:
        if "provider" in worker:
            require_remote_target(worker["provider"], worker["model"], worker["route"])
        elif "route" in worker:
            require_remote_model(worker["route"])
        require_remote_model(*(worker[key] for key in ("provider_alias", "catalog_id") if key in worker))
    for settings in config["supervisors"].values():
        require_remote_model(settings["model"])
