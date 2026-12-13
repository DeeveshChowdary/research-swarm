"""Keyless hosted models with independently verified public math evidence."""

import json
import re
import time
from pathlib import Path

from .gateways import HORDE_URL, adapter, exact_id
from .inference import require_remote_target
from .model import SwarmError, canonical, digest, require
from .verification import verify_artifact

GATEWAY = {"kind": "aihorde", "base_url": HORDE_URL, "free_only": True, "strict_pinning": True}
LIMITS = (10, 25, 50, 100)
BENCHMARK = "Reply with the number 42 only."
OBJECTIVE = "Independently calculate the sum of the squares of the integers from 1 through 7."
TASK = OBJECTIVE + " Reply with the integer only."
REVISION = "Recalculate 1² + 2² + 3² + 4² + 5² + 6² + 7². Reply with the final integer only."
SUPERVISOR_REVISION = ("Independently add all seven squared terms: 1 + 4 + 9 + 16 + 25 + 36 + 49. "
                       "Include the last term. Reply with the final integer only.")
PUBLIC_PROMPTS = tuple([{"role": "user", "content": prompt}]
                       for prompt in (BENCHMARK, TASK, REVISION, SUPERVISOR_REVISION))
SUPERVISOR_TOKENS = 256
INVALID_ANSWER = "Expected one unambiguous integer answer in the completion"
EXPRESSION = "+".join(f"{value}^2" for value in range(1, 8))
SLOTS = "public-trial-slots.json"
PREFERRED = ("koboldcpp/Llama-3.2-3B-Instruct", "koboldcpp/Qwen2.5-1.5B-Instruct",
             "koboldcpp/Apertus-v1.5-8B", "koboldcpp/Qwen3-0.6B", "koboldcpp/Inkling-2-Mini")


def horde_workers(rows):
    models = []
    for name in dict.fromkeys((*PREFERRED, *sorted(rows))):
        if name not in rows or rows[name].get("owned_by") != "aihorde":
            continue
        try:
            exact_id(name, "Horde model")
            require_remote_target("aihorde", name, name)
        except SwarmError:
            continue
        models.append(name)
    workers = [
        {"id": "horde-" + digest(name)[:16], "gateway": "aihorde", "provider": "aihorde",
         "route": name, "model": name, "capabilities": ["math"], "cost": "free", "provider_concurrency": 1,
         "cooldown_seconds": 0, "rpm": 6}
        for name in models[:32]
    ]
    return workers


def configuration(rows: dict, limit: int) -> dict:
    require(limit in LIMITS, "Choose 10, 25, 50 or 100 workers")
    workers = horde_workers(rows)
    require(len(workers) >= 2, "Fewer than two exact public trial models are advertised")
    return {"inference_mode": "remote_only", "workers": workers, "gateways": {"aihorde": GATEWAY}, "parallelism": limit}


def spec(workers: list[dict], *, supervisor_trial: bool = False) -> dict:
    require(1 <= len(workers) <= 2 if supervisor_trial else 2 <= len(workers) <= 32,
            "Use one or two benchmarked models for supervision acceptance or two or more for the public math trial")
    slots = ({"answer-1.json": [worker["id"] for worker in workers]} if supervisor_trial else
             {f"answer-{index}.json": worker["id"] for index, worker in enumerate(workers, 1)})
    return {"objective": OBJECTIVE, "inputs": {SLOTS: canonical(slots)}, "outputs": list(slots), "checks": [],
            "scientific_checks": [{"id": Path(name).stem, "kind": "artifact", "artifact_kind": "identity",
                                   "output": name} for name in slots]}


def matches(brief: dict) -> bool:
    return brief["objective"] == OBJECTIVE and SLOTS in brief["inputs"]


def check_supervisor_plan(proposal, brief):
    task, = proposal["tasks"]
    slots = json.loads(brief["inputs"][SLOTS])
    candidates = next(iter(slots.values()))
    require(task.get("executor", "worker") == "worker" and not task["depends_on"]
            and task["capability"] == "math" and task.get("max_attempts") == 1
            and task.get("worker_candidates") == (candidates if isinstance(candidates, list) else [candidates]),
            "Supervisor acceptance must delegate one attempt to the ordered pinned remote math routes")
    return proposal


def plan(brief: dict) -> dict:
    slots = json.loads(brief["inputs"][SLOTS])
    return {"tasks": [{"id": Path(name).stem, "instruction": TASK, "outputs": [name], "depends_on": [],
                       "capability": "math", "worker_candidates": worker if isinstance(worker, list) else [worker], "max_attempts": 2}
                      for name, worker in slots.items()]}


def answer(worker: dict, prompt: str, audit, *, gateway=GATEWAY, supervisor_trial=False) -> str:
    tokens = (SUPERVISOR_TOKENS if supervisor_trial else 32) if gateway["kind"] == "aihorde" else 512
    response = adapter(gateway).chat(worker, {"messages": [{"role": "user", "content": prompt}],
                                            "temperature": 0, "max_tokens": tokens}, audit)
    choice = response["choices"][0]
    text = choice.get("message", {}).get("content") if isinstance(choice, dict) else None
    return parse_answer(text)


def parse_answer(text: str | None) -> str:
    if isinstance(text, str):
        text = text.strip()
        # Some exact remote models include their reasoning in the content field.
        # Check only the complete final answer after a closed wrapper.
        text = re.sub(r"^<(think|analysis)>.*?</\1>\s*", "", text, count=1, flags=re.I | re.S)
        wrapper = re.fullmatch(r"(?:<final>(.*?)</final>|\*\*(.+?)\*\*|\\boxed\{(.+?)\}|\x60\x60\x60(?:text)?\s+(.+?)\s*\x60\x60\x60)",
                               text, re.I | re.S)
        if wrapper:
            text = next(group for group in wrapper.groups() if group is not None).strip()
    match = re.fullmatch(r"(?:(?:[0-9]{1,4} *\+ *){1,12}[0-9]{1,4} *= *|(?:the (?:sum|answer) is |final answer:\s*))?"
                         r"([0-9]{1,8})\.?", text, re.I) if isinstance(text, str) else None
    require(match is not None, INVALID_ANSWER)
    return str(int(match[1]))


def artifact(value: str, *, expected=EXPRESSION) -> str:
    return canonical({"kind": "identity", "lhs": expected, "rhs": value})


def valid_artifacts(outputs: dict) -> bool:
    try:
        for contents in outputs.values():
            data = json.loads(contents)
            if not (isinstance(data, dict) and data.keys() == {"kind", "lhs", "rhs"}
                    and data["kind"] == "identity" and data["lhs"] == EXPRESSION
                    and isinstance(data["rhs"], str) and re.fullmatch(r"[0-9]{1,8}", data["rhs"])):
                return False
    except (ValueError, TypeError):
        return False
    return bool(outputs)


def benchmark(store, workers, *, force=False):
    from .pool import PROBE_TTL, scope

    existing = store.benchmarks()
    for worker in workers:
        target = scope(worker, GATEWAY)
        prior = existing.get(target)
        if not force and prior and time.time() - prior["tested"] < (PROBE_TTL if all(prior["checks"].values()) else 900):
            continue
        reservation = store.reserve_model(worker, 1)
        if reservation is None:
            continue
        calls, errors = [], {}
        checks = {"attribution": False, "exact_answer": False}
        try:
            value = answer(worker, BENCHMARK, calls.append)
            checks["exact_answer"] = verify_artifact(json.loads(artifact(value, expected="42")))["status"] == "verified"
        except SwarmError as exc:
            errors["completion"] = str(exc)
        finally:
            checks["attribution"] = bool(calls and calls[-1]["status"] == "passed")
            retry = max((call["quota"].get("retry_after", 0) for call in calls), default=0)
            store.finish_model(reservation[0], len(calls), retry)
        store.save_benchmark(target, {"tested": time.time(), "checks": checks, "errors": errors, "calls": calls})


def prepare(store, limit: int) -> tuple[dict, dict]:
    from .config import load_config
    from .pool import ModelPool

    raw = configuration(adapter(GATEWAY).catalog(), limit)
    config = load_config(raw, fixture=True, allow_paid=False)
    pool = ModelPool(store, config)
    pool.discover()
    benchmark(store, config["workers"])
    ready = pool.candidates(refresh=True)
    return spec([worker for worker in config["workers"] if worker["id"] in ready]), raw
