"""Tracked, model-free notebook execution using the official Colab CLI client."""

import fcntl
import json
import math
import os
import signal
import sys
import uuid
from contextlib import closing
from importlib.metadata import version
from pathlib import Path

from . import campaign, supervisors
from .model import SwarmError, require
from .runtime import _process
from .store import Store

CLI_VERSION = "0.8.1"
NOTEBOOK = """import json, platform, subprocess, torch
assert torch.cuda.is_available(), "CUDA is unavailable"
gpu, memory, driver = subprocess.check_output(
    ["nvidia-smi", "--query-gpu=name,memory.total,driver_version", "--format=csv,noheader,nounits"],
    text=True, timeout=8).strip().split(", ")
x = torch.arange(8, device="cuda", dtype=torch.int64)
print("SWARM_GPU " + json.dumps({"gpu": gpu, "memory_mib": int(memory), "driver": driver,
      "torch": torch.__version__, "python": platform.python_version(),
      "result": int((x * x).sum().item())}))
"""


def track(store, run, root, step, interpreter):
    if not interpreter:
        raise campaign.Blocked("Colab is unavailable in this server. Start with the pinned official CLI interpreter or activate a hosted notebook manually.")
    path = Path(interpreter)
    if not path.is_absolute() or not path.is_file():
        raise campaign.Blocked("The configured Colab CLI Python interpreter is unavailable.")
    existing = store.checkpoint(run, "colab-receipt")
    if existing is None:
        env = supervisors.session_env()
        env["PYTHONPATH"] = str(Path(__file__).resolve().parents[1])
        env["COLAB_CLI_ASSIGN_RETRIES"] = "0"
        env["COLAB_CLI_REQUEST_TIMEOUT"] = "20"
        try:
            reply = _process([str(path), "-m", "research_swarm.colab", str(store.root), run], root, env, 155)
        except (SwarmError, OSError) as exc:
            raise campaign.Blocked("The Colab controller was interrupted. Resume will reconcile its own notebook before allocating.") from exc
        existing = store.checkpoint(run, "colab-receipt")
        if existing is None:
            events = [event for event in store.events(run) if event.get("resource") == "colab"
                      and event.get("status") in ("blocked", "failed")]
            detail = events[-1]["evidence"]["message"] if events else f"Controller exited with status {reply.code}"
            raise campaign.Blocked(detail)
    return campaign.result(existing, "colab-runtime.json", existing)


def notebook_result(messages):
    for message in messages:
        value = message.get("content", message)
        for line in str(value.get("text", "")).splitlines():
            if line.startswith("SWARM_GPU "):
                data = json.loads(line.removeprefix("SWARM_GPU "))
                require(set(data) == {"gpu", "memory_mib", "driver", "torch", "python", "result"}
                        and data["result"] == 140 and type(data["memory_mib"]) is int and data["memory_mib"] > 0
                        and all(isinstance(data[key], str) and 0 < len(data[key]) <= 100
                                for key in ("gpu", "driver", "torch", "python")),
                        "Unexpected Colab smoke result")
                return data
    raise SwarmError("Notebook did not return a verified CUDA result")


def _limits(client):
    info = client.get_consumption_user_info()
    values = {"paid_balance": info.paid_compute_units_balance, "rate": info.consumption_rate_hourly,
              "active": info.assignments_count}
    require(all(type(value) in (float, int) and math.isfinite(value) for value in values.values()),
            "Colab did not report checkable allocation limits")
    return values


def use_client(client, types, journal, log):
    accelerator, shape, variant, existing_type, runtime_type = types
    parameters = {"variant": variant.GPU, "accelerator": accelerator.T4, "shape": shape.STANDARD}
    if journal.exists():
        nonce = uuid.UUID(journal.read_text(encoding="ascii"))
        log("reconciling", "Checking this campaign's previous notebook allocation")
        previous = client._get_assignment(nonce, **parameters)
        if isinstance(previous, existing_type):
            client.unassign(previous.endpoint)
            log("released", "Released the campaign's interrupted assignment")
        # A timed-out POST may not have become visible yet. Treat a remaining assignment
        # as ambiguous and preserve the journal for operator review.
        require(_limits(client)["active"] == 0, "The prior notebook allocation could not be reconciled safely")
        journal.unlink()

    limits = _limits(client)
    log("preflight", "Checked free Colab allocation limits", preflight=limits)
    require(not any(limits.values()),
            "Free Colab preflight did not confirm zero balance, rate and active assignments")
    nonce = uuid.uuid4()
    with os.fdopen(os.open(journal, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "w") as handle:
        handle.write(str(nonce))
        handle.flush()
        os.fsync(handle.fileno())
    log("allocating", "Requesting one standard T4 through the official notebook client")
    allocation = None
    runtime = None
    measured = None
    try:
        allocation = client.assign(nonce, **parameters)
        log("allocated", "Standard GPU notebook allocation returned")
        runtime = runtime_type(allocation.runtime_proxy_info.url, allocation.runtime_proxy_info.token)
        log("running", "Executing the fixed CUDA smoke-test cell")
        measured = notebook_result(runtime.execute_code(NOTEBOOK, allow_stdin=False, timeout=45))
        log("output", "Executed and verified CUDA sum of squares", gpu=measured)
    finally:
        if runtime is not None:
            try:
                runtime.stop()
            except Exception:
                pass
        if allocation is None:
            # An allocation request can finish remotely after a local timeout. Leave its
            # stable notebook reference for reconciliation, and never send a second POST here.
            log("cleanup_pending", "Allocation outcome is uncertain; resume reconciles this notebook")
        else:
            log("releasing", "Releasing this campaign's notebook assignment")
            client.unassign(allocation.endpoint)
            postflight = _limits(client)
            log("released", "Notebook assignment released", postflight=postflight)
            journal.unlink()
    return {"gpu": measured, "preflight": limits, "postflight": postflight, "cleanup": "released",
            "transport": "official notebook client", "cli_version": CLI_VERSION}


def child(state, run):
    with closing(Store(state)) as store:
        record = store.run(run)
        data = campaign.campaign(record)
        require(data and data["origin"] == "observed" and data["template"] == campaign.TEMPLATE
                and any(step["id"] == "gpu" for step in data["steps"])
                and store.is_active(run) and record["status"] == "running", "No active tracked GPU step")
        step = next(step for step in data["steps"] if step["id"] == "gpu")

        def log(status, message, **details):
            store.event(run, "campaign_gpu", {"task": step["id"], "actor": campaign.actor("colab"),
                        "kind": "colab", "resource": "colab", "origin": "observed",
                        "status": status, "evidence": {"message": message, **details}})

        with (store.root / "colab.lock").open("a") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                if store.checkpoint(run, "colab-receipt") is not None:
                    return 0
                require(version("google-colab-cli") == CLI_VERSION, "Use the tested official google-colab-cli 0.8.1")
                from colab_cli.auth import _get_token_from_keyring
                from colab_cli.client import Accelerator, Assignment, Client, Prod, Shape, Variant
                from colab_cli.runtime import ColabRuntime
                from google.auth.transport.requests import AuthorizedSession
                from google.oauth2.credentials import Credentials

                cached = _get_token_from_keyring()
                require(bool(cached), "Existing official Colab sign-in is unavailable. Activate a hosted notebook manually.")
                with AuthorizedSession(Credentials.from_authorized_user_info(json.loads(cached))) as session:
                    client = Client(Prod(), session, use_public_api=False)
                    receipt = use_client(client, (Accelerator, Shape, Variant, Assignment, ColabRuntime),
                                         store.root / run / "colab-notebook", log)
                store.save(run, "colab-receipt", receipt)
                return 0
            except Exception as exc:
                if isinstance(exc, SwarmError):
                    message = str(exc)
                elif isinstance(exc, BlockingIOError):
                    message = "Another tracked Colab job has an active controller"
                else:
                    status_code = getattr(getattr(exc, "response", None), "status_code", None)
                    message = (f"Official Colab notebook access failed ({type(exc).__name__}"
                               + (f", HTTP {status_code}" if status_code else "")
                               + "). Use the supported hosted notebook activation if free access is available.")
                log("blocked", message)
                return 1


def interrupt(*_):
    raise InterruptedError("Colab controller interrupted")


if __name__ == "__main__":
    signal.signal(signal.SIGTERM, interrupt)
    signal.signal(signal.SIGINT, interrupt)
    signal.signal(signal.SIGALRM, interrupt)
    signal.alarm(125)
    try:
        raise SystemExit(child(Path(sys.argv[1]), sys.argv[2]))
    finally:
        signal.alarm(0)
