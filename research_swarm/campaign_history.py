"""Import the December pilot directly from its pinned Git tree."""

import json
import re
from hashlib import sha1
from pathlib import Path

from . import campaign
from .model import SwarmError, canonical, digest, require
from .runtime import _process
from .supervisors import session_env

RESEARCH_URL = "https://github.com/DeeveshChowdary/independent-research"
HARNESS_URL = "https://github.com/DeeveshChowdary/research-swarm"
PILOT = "81fa38107954c0e63e60fe7ce8faa73485fbea94"
PREFIX = "research-discovery/2026-12/swarm-pilot/"
BRANCH = "research/codex-swarm-pilot-2026-12-12"


def _git(repo, *args):
    result = _process(["git", "--no-pager", "-C", str(repo), *args], repo, session_env(), 20)
    require(result.code == 0, "Unable to read the requested local Git evidence")
    return result.stdout


def _artifacts(repo, names):
    return {name: _git(repo, "cat-file", "blob", f"{PILOT}:{PREFIX}{name}") for name in names}


def _sha_info(repo, values):
    sources = {}
    for name, value in values.items():
        blob = _git(repo, "rev-parse", f"{PILOT}:{PREFIX}{name}").strip()
        raw = value.encode("utf-8")
        require(sha1(f"blob {len(raw)}\0".encode() + raw).hexdigest() == blob,
                f"Imported text differs from Git blob: {name}")
        sources[name] = {"sha256": campaign.bytes_hash(value), "git_blob": blob,
                         "url": f"{RESEARCH_URL}/blob/{PILOT}/{PREFIX}{name}"}
    return sources


def import_pilot(store, repo):
    repo = repo.resolve()
    # A pinned commit protects the source even if the supplied checkout has local edits.
    require(_git(repo, "rev-parse", f"{PILOT}^{{commit}}").strip() == PILOT, "The pinned pilot commit is unavailable")
    run = digest(["december-pilot", PILOT])[:16]
    timestamp = int(_git(repo, "show", "-s", "--format=%ct", PILOT).strip())
    groups = [
        ("topic", "Research history and topic selection", "topic_selection", ["HANDOFF.md", "PROTOCOL.md"]),
        ("prior-art", "Recorded literature and prior-art assessment", "literature", ["REPORT.md"]),
        ("claude-plan", "Claude proposal", "supervisor_plan", ["evidence/proposal-claude.json"]),
        ("codex-plan", "Codex proposal", "supervisor_plan", ["evidence/proposal-codex.json"]),
        ("worker", "Kilo model challenge", "worker_assignment", ["evidence/proposal-worker.json"]),
        ("claude-implementation", "Claude implementation attempt", "implementation", ["evidence/implementation-claude.json"]),
        ("claude-reference", "Claude reference attempt", "implementation", ["evidence/reference-claude.json"]),
        ("implementation", "Selector implementation and independent oracle", "implementation",
         ["evidence/implementation-codex.json", "codex_bound.py", "reference.py", "screen.py", "test_screen.py"]),
        ("trace", "Frozen risk-trace replay", "verification", ["trace_headroom.py", "results/trace_headroom.json"]),
        ("cpu", "Exact integer CPU screen", "cpu_experiment", ["results/synthetic.json"]),
        ("gpu-smoke", "Colab T4 smoke and release", "colab", ["results/colab-smoke.json", "COLAB.md"]),
        ("gpu", "Colab T4 paired operator comparison and release", "colab",
         ["results/colab-operator.json", "gpu_operator.py", "colab_operator.py"]),
        ("claude-review", "Claude tie objection and executable witness", "supervisor_objection",
         ["evidence/review-claude.json", "claude_witness.py"]),
        ("codex-review", "Codex independent interpretation", "supervisor_objection", ["evidence/review-codex.json"]),
        ("publication", "Negative T4 finding and frozen Git artifacts", "git",
         ["verify.py", "evidence/dispatch.py", "evidence/prompts.json"]),
    ]
    steps = []
    saved = {}
    for task, title, kind, names in groups:
        step = campaign.definition(task, title, kind)
        artifact_text = _artifacts(repo, names)
        source = _sha_info(repo, artifact_text)
        event_time = None
        status = "passed"
        detail = {"message": title, "source_files": names}
        first = names[0]
        if first.startswith("evidence/") and first.endswith(".json"):
            call = json.loads(artifact_text[first])
            step["actor"] = {"id": call["actor"], "model": call["model"], "kind": call["mode"]}
            detail.update(response=call.get("response"), error=call.get("error"),
                          elapsed_seconds=call["elapsed_seconds"], prompt_sha256=call["prompt_sha256"])
            if call.get("calls"):
                wire = call["calls"][0]
                detail["remote_call"] = wire
                event_time = wire.get("ended_at")
            if call.get("error") or task == "claude-reference":
                status = "failed"
                if task == "claude-reference":
                    detail["reason"] = "Recorded response contained unresolved source placeholders"
        elif task == "cpu":
            cpu = json.loads(artifact_text[first])
            detail.update(metrics={name: group["candidate_comparison"] for name, group in cpu["summary"].items()},
                          gate_passed=cpu["gate_passed"])
            step["owner"] = "cpu"
        elif kind == "colab":
            gpu = json.loads(artifact_text[first])
            detail.update(status=gpu["status"], cleanup=gpu["cleanup"], gpu=gpu.get("smoke") or {
                "gpu": gpu["operator"]["gpu"], "torch": gpu["operator"]["torch"],
                "ratios": gpu["operator"]["ratios"]}, postflight_active=gpu["postflight_active"])
            step["owner"] = "colab"
        elif task == "publication":
            detail.update(branch=BRANCH, commit=PILOT, url=f"{RESEARCH_URL}/commit/{PILOT}",
                          decision="Stop the current GPU implementation")
            event_time = timestamp
        steps.append(step)
        saved[task] = (status, event_time, artifact_text, source, detail)

    spec = {"objective": "December 2026 pilot · append-aware exact Quest page selection",
            "campaign": {"template": "december-quest-pilot", "origin": "historical", "steps": steps,
                         "repository": {"url": RESEARCH_URL, "commit": PILOT, "branch": BRANCH}}}
    config = {"workers": [], "supervisors": {}, "gateways": {}, "inference_mode": "remote_only"}
    # Import all historical events, artifacts and terminal status in one transaction.
    with store.db:
        changed = store.db.execute(
            "INSERT OR IGNORE INTO runs VALUES (?, ?, 0, ?, ?, 'succeeded', NULL)",
            (run, timestamp, canonical(spec), canonical(config))).rowcount
        if changed:
            for step in steps:
                task = step["id"]
                status, event_time, artifacts, sources, detail = saved[task]
                store._save(run, f"output:{task}", {"status": status, "evidence": detail, "artifacts": artifacts,
                             "sources": sources, "hashes": {name: ref["sha256"] for name, ref in sources.items()}})
                store._event(run, "campaign_activity", {
                    "task": task, "kind": step["kind"], "title": step["title"], "origin": "historical",
                    "actor": step.get("actor") or campaign.actor(step["owner"]), "occurred_at": event_time,
                    "status": status, "evidence": {**detail, "source": sources},
                })
    return run


def record_git(store, run, repo, ref):
    record = store.run(run)
    data = campaign.campaign(record)
    require(data is not None and data["origin"] == "observed", "Select an observed campaign")
    repo = repo.resolve()
    raw = _git(repo, "remote", "get-url", "origin").strip()
    url = raw.removesuffix(".git").replace("git@github.com:", "https://github.com/")
    require(url.lower() in (RESEARCH_URL.lower(), HARNESS_URL.lower()), "Origin is not a research project repository")
    commit = _git(repo, "rev-parse", "--verify", "--end-of-options", f"{ref}^{{commit}}").strip()
    require(bool(re.fullmatch(r"[0-9a-f]{40}", commit)), "Unable to resolve an exact Git commit")
    branch = ref
    if ref == "HEAD":
        try:
            branch = _git(repo, "symbolic-ref", "-q", "HEAD").strip().removeprefix("refs/heads/")
        except SwarmError:
            branch = None
    event = {"repo": url, "commit": commit, "branch": branch, "url": f"{url}/commit/{commit}"}
    with store.lock(run):
        campaign.emit(store, run, campaign.definition("git", "Recorded a research Git revision", "git"), "passed", event)
    return event
