"""A bounded research workflow using the swarm's run, attempt and checkpoint store."""

import json
import time
import uuid
from pathlib import Path

from . import discovery, managed, supervisors
from .gateways import assignment
from .inference import MODE
from .model import SwarmError, canonical, digest, require
from .runtime import workspace
from .store import Store

TEMPLATE = "selector-cost-screen-v1"
OBJECTIVE = "Falsify a metadata-only speedup claim for exact KV page selection."
WORKER = managed.worker_for("kilo-gateway", "nvidia/nemotron-3.5-lightning:free")
NATIVE = {"claude": {"auth": "session", "model": "claude-sonnet-4-6"},
          "codex": {"auth": "session", "model": "gpt-6.2-sol"}}
TOPIC = ("Page selection can save scoring work while increasing total cost. Screen the "
         "deployment claim with a bounded integer cost model, including summary overhead.")
SOURCE = "https://proceedings.mlr.press/v235/tang24l.html"
QUESTION = ("Full scoring costs pages × score_cost. The candidate costs "
            "survivors × score_cost + buckets × bound_cost + setup. All counts and costs "
            "are positive integers; survivors < pages. This is an abstract cost model. "
            "A counterexample has fewer scores and a strictly higher modeled total cost.")


class Blocked(SwarmError):
    """A dependency, availability check or explicit approval prevents execution."""


def definition(task, title, kind, owner="operator", depends=()):
    return {"id": task, "title": title, "kind": kind, "owner": owner, "depends_on": list(depends)}


def steps(gpu):
    result = [
        definition("topic", "Select the cost-screen question", "topic_selection"),
        definition("literature", "Retrieve Quest from the ICML proceedings", "literature", depends=("topic",)),
        definition("plan", "Propose a falsification plan", "supervisor_plan", "claude", ("literature",)),
        definition("candidate", "Generate an independent counterexample", "worker_assignment", "worker", ("plan",)),
        definition("implementation", "Implement the matched cost comparison", "implementation", "cpu", ("candidate",)),
        definition("cpu", "Enumerate the bounded cost grid", "cpu_experiment", "cpu", ("implementation",)),
        definition("verify", "Verify the witness and test the opposite claim", "verification", "verifier", ("cpu",)),
        definition("objection", "Challenge the experiment and its implications", "supervisor_objection", "codex", ("verify",)),
    ]
    if gpu:
        result.append(definition("gpu", "Run a model-free CUDA notebook smoke test", "colab", "colab", ("verify",)))
    result.append(definition("findings", "Publish findings and falsification decision", "findings",
                             depends=("objection", "gpu") if gpu else ("objection",)))
    return result


def campaign(record):
    return record["spec"].get("campaign")


def actor(owner):
    if owner in NATIVE:
        return {"id": owner, "kind": "native", "provider": {"claude": "Anthropic", "codex": "OpenAI"}[owner],
                "model": NATIVE[owner]["model"], "usage": "included_subscription"}
    if owner == "worker":
        return {"id": WORKER["id"], "kind": "remote_api", **assignment(WORKER)}
    return {"id": owner, "kind": "resource" if owner == "colab" else "local"}


def start(store: Store, *, gpu=False):
    run = uuid.uuid4().hex[:16]
    spec = {"objective": OBJECTIVE, "campaign": {"origin": "observed", "template": TEMPLATE, "steps": steps(gpu)}}
    store.add_run(run, spec, {"inference_mode": MODE, "supervisors": NATIVE,
                             "supervisor_usage": "included_subscription", "workers": [WORKER],
                             "gateways": {"kilo-gateway": managed.settings("kilo-gateway")}}, False)
    return run


def checkpoint(store, run, task):
    return store.checkpoint(run, f"output:{task}")


def emit(store, run, step, status, evidence=None, *, origin="observed", occurred_at=None):
    store.event(run, "campaign_activity", {
        "task": step["id"], "kind": step["kind"], "title": step["title"], "actor": step.get("actor") or actor(step["owner"]),
        "status": status, "origin": origin, "occurred_at": occurred_at if origin == "historical" else time.time(),
        "evidence": evidence or {},
    })


def output(evidence, **artifacts):
    return {"evidence": evidence, "artifacts": artifacts,
            "hashes": {name: bytes_hash(text) for name, text in artifacts.items()}}


def result(evidence, filename=None, data=None):
    return output(evidence, **({filename: json.dumps(data, ensure_ascii=False, indent=2) + "\n"} if filename else {}))


def _retrieve():
    try:
        body = discovery._fetch(SOURCE, {})
    except OSError as exc:
        raise Blocked(f"Published proceedings unavailable ({type(exc).__name__})") from exc
    page = body.decode("utf-8")
    title = discovery._plain(page.split("<title>", 1)[-1].split("</title>", 1)[0], 250)
    require("quest" in title.casefold() and "long-context" in title.casefold(),
            "Expected Quest proceedings record was absent")
    information = {"title": title, "url": SOURCE, "response_sha256": bytes_hash(page)}
    return output(information, **{"quest-source.json": json.dumps(information, indent=2) + "\n",
                                 "quest-proceedings.html": page})


def _native(owner, docker, path, prompt, *, effort=None):
    try:
        config = {**NATIVE[owner], "effort": effort} if effort else NATIVE[owner]
        reply = supervisors.generate(owner, config, docker, path, "none", prompt)
    except (OSError, SwarmError) as exc:
        raise Blocked(f"{owner} included CLI unavailable: {exc}") from exc
    if reply.code:
        raise Blocked(f"{owner} CLI exited with {reply.code}: {supervisors.failure_reason(reply)}")
    text = reply.stdout.strip()
    require(0 < len(text) <= 6000, f"{owner} returned an empty or overlong decision")
    return text


def _worker(store, run, prompt):
    reservation = store.reserve_model(WORKER, 1)
    if reservation is None:
        raise Blocked("Pinned keyless worker is at its free quota. Resume after the quota resets.")
    calls = []

    def audit(call):
        calls.append(call)
        store.event(run, "gateway_call", {"task": "candidate", **call})

    try:
        reply = managed.Managed(managed.settings("kilo-gateway")).chat(
            WORKER, {"messages": [{"role": "user", "content": prompt}], "max_tokens": 2300}, audit)
        content = reply["choices"][0]["message"].get("content") or ""
        if "</think>" in content:
            content = content.rsplit("</think>", 1)[1]
        witness = discovery.decode_completion(content, FIELDS)
        if isinstance(witness, list):
            witness = dict(zip(FIELDS, witness, strict=True))
        check_inputs(witness)
        require(any(call.get("status") == "passed" and call.get("observed") for call in calls),
                "The worker response lacked observed model identity")
        return result({"witness": witness, "prompt_sha256": digest(prompt), "remote_call": calls[-1]},
                      "worker-witness.json", witness)
    except (SwarmError, OSError, KeyError, IndexError, TypeError, ValueError) as exc:
        if calls and calls[-1].get("status") != "passed":
            detail = calls[-1]
            reason = f"HTTP {detail['http_status']}" if detail.get("http_status") else detail["status"]
            raise Blocked(f"Pinned free worker unavailable ({reason}). Resume uses the same model.") from exc
        raise SwarmError(f"The pinned worker did not return a valid bounded witness ({type(exc).__name__})") from exc
    finally:
        store.finish_model(reservation[0], len(calls), max(
            (call.get("quota", {}).get("retry_after", 0) for call in calls), default=0))


FIELDS = ["pages", "survivors", "score_cost", "buckets", "bound_cost", "setup"]


def check_inputs(witness):
    require(isinstance(witness, dict) and set(witness) == set(FIELDS)
            and all(type(value) is int and 1 <= value <= 16 for value in witness.values())
            and witness["survivors"] < witness["pages"], "Witness is outside the bounded domain")


def cost(witness):
    return {"full": witness["pages"] * witness["score_cost"],
            "candidate": witness["survivors"] * witness["score_cost"]
            + witness["buckets"] * witness["bound_cost"] + witness["setup"]}


def grid():
    from itertools import product

    counts = {"cases": 0, "slower": 0, "tied": 0, "faster": 0}
    for values in product(range(1, 7), repeat=len(FIELDS)):
        case = dict(zip(FIELDS, values, strict=True))
        if case["survivors"] >= case["pages"]:
            continue
        totals = cost(case)
        counts["cases"] += 1
        counts["slower" if totals["candidate"] > totals["full"] else
               "tied" if totals["candidate"] == totals["full"] else "faster"] += 1
    return counts


def verify(witness, metrics):
    # Compare a savings inequality against grouping/counting weighted work.
    check_inputs(witness)
    totals = cost(witness)
    direct_full = len([1] * witness["pages"] * witness["score_cost"])
    direct_candidate = len([1] * witness["survivors"] * witness["score_cost"]
                           + [1] * witness["buckets"] * witness["bound_cost"] + [1] * witness["setup"])
    require(totals == {"full": direct_full, "candidate": direct_candidate}, "Independent cost check disagreement")
    # Group by overhead (computed independently of the experiment's cost function).
    from collections import Counter
    from itertools import product

    overheads = Counter(b * c + s for b, c, s in product(range(1, 7), repeat=3))
    slower = tied = faster = 0
    for gap, score in product(range(1, 6), range(1, 7)):
        savings = gap * score
        for overhead, count in overheads.items():
            weighted = (6 - gap) * count
            if overhead > savings:
                slower += weighted
            elif overhead == savings:
                tied += weighted
            else:
                faster += weighted
    require(metrics == {"cases": slower + tied + faster, "slower": slower, "tied": tied, "faster": faster},
            "Independent grid check disagreement")
    return {"passed": True, "worker_witness_valid": direct_candidate > direct_full,
            "witness_cost": totals, "metrics": metrics, "claim": "falsified" if slower else "survived"}


class Workflow:
    def __init__(self, store, run, root, docker, colab_python=None):
        self.store, self.run, self.root, self.docker = store, run, root, docker
        self.colab_python = colab_python

    def evidence(self, task):
        return checkpoint(self.store, self.run, task)["evidence"]

    def execute(self, step, path):
        name = step["id"]
        if name == "topic":
            return output({"question": TOPIC, "scope": "synthetic bound and one public source"})
        if name == "literature":
            return _retrieve()
        if name in ("plan", "objection"):
            owner = step["owner"]
            if name == "plan":
                prompt = ("Give an independent 80-word falsification plan. Identify one confounder and "
                          "delegate a bounded integer witness to a worker. Do not claim novelty.\n"
                          + QUESTION + "\nPrimary-source context: " + self.evidence("literature")["title"])
            else:
                prompt = ("Independently challenge these verified synthetic results in 80 words. State one "
                          "objection and whether real traces are needed. Do not invent a GPU or decoder benchmark.\n"
                          + QUESTION + "\n" + canonical(self.evidence("verify")))
            text = _native(owner, self.docker, path, prompt)
            return output({"decision": text, "prompt_sha256": digest(prompt)}, **{name + ".md": text + "\n"})
        if name == "candidate":
            prompt = (QUESTION + "\nSupervisor plan for context (we verify independently): "
                      + self.evidence("plan")["decision"] + "\nReturn one JSON object with exactly " + ", ".join(FIELDS)
                      + ". All values must be integers from 1 to 16. Return only the object.")
            return _worker(self.store, self.run, prompt)
        if name == "implementation":
            # Checked-in experiment code is the executable implementation. Freeze the exact source.
            source = Path(__file__).read_text(encoding="utf-8")
            return output({"method": "integer score plus summary overhead", "source_sha256": bytes_hash(source)},
                          **{"experiment-source.py": source})
        if name == "cpu":
            metrics = grid()
            return result(metrics, "cpu-grid.json", metrics)
        if name == "verify":
            receipt = verify(self.evidence("candidate")["witness"], self.evidence("cpu"))
            if not receipt["worker_witness_valid"]:
                # The independently computed negative result remains visible even when the worker is wrong.
                emit(self.store, self.run, step, "rejected", receipt)
            return result(receipt, "verification.json", receipt)
        if name == "gpu":
            from .colab import track

            return track(self.store, self.run, self.root, step, self.colab_python)
        require(name == "findings", f"Unknown campaign task: {name}")
        receipt = self.evidence("verify")
        source = self.evidence("literature")
        worker_status = "verified" if receipt["worker_witness_valid"] else "rejected"
        report = ("# Page-selection cost screen\n\n"
                  f"The universal metadata-only speedup claim was {receipt['claim']} on the bounded cost grid.\n\n"
                  f"Out of {receipt['metrics']['cases']:,} cases, {receipt['metrics']['slower']:,} "
                  f"were slower, {receipt['metrics']['tied']:,} tied, and {receipt['metrics']['faster']:,} were faster. "
                  f"The remote worker's witness was {worker_status}.\n\n"
                  "These are integer cost-model results. GPU testing in this workflow checks runtime access only. "
                  "Real Quest score traces and a matched kernel comparison remain necessary.\n\n"
                  f"Primary source: [{source['title']}]({source['url']}).\n\n"
                  "The independent supervisor objection is in objection.md.\n")
        return output({"decision": receipt["claim"], "worker_witness": worker_status, "metrics": receipt["metrics"]},
                      **{"research-findings.md": report})


def resume(store, record, root, docker, *, allow_subscription, allow_paid, colab_python=None):
    data = campaign(record)
    if data["template"] == "research-tournament-v1":
        from . import tournament

        tournament.resume(store, record, root, docker, allow_subscription, allow_paid)
        return
    require(data["origin"] == "observed" and data["template"] == TEMPLATE, "Historical campaigns are read-only")
    require(allow_subscription and not allow_paid, "Campaigns require included-subscription authorization")
    run = record["id"]
    definitions = {step["id"]: step for step in data["steps"]}
    for attempt in store.attempts(run):
        if attempt["status"] == "running":
            emit(store, run, definitions[attempt["task"]], "interrupted",
                 {"attempt": attempt["number"], "reason": "Previous scheduler process exited"})
    store.recover(run)
    store.set_status(run, "running")
    workflow = Workflow(store, run, root, docker, colab_python)
    for step in data["steps"]:
        task = step["id"]
        if checkpoint(store, run, task) is not None:
            continue
        attempts = [item for item in store.attempts(run) if item["task"] == task]
        number = len(attempts) + 1
        owner = step["owner"]
        identity = actor(owner)
        agent = {**WORKER} if owner == "worker" else {"id": owner, "supervisor_identity": identity}
        path = workspace(root / "workspaces", task, {})
        store.start_attempt(run, task, number, agent, path)
        emit(store, run, step, "running", {"attempt": number})
        try:
            require(all(checkpoint(store, run, prerequisite) is not None for prerequisite in step["depends_on"]),
                    "The campaign task is missing a required checkpoint")
            value = workflow.execute(step, path)
        except Exception as exc:
            status = "blocked" if isinstance(exc, Blocked) else "failed"
            error = str(exc)[:800] if isinstance(exc, SwarmError) else type(exc).__name__
            store.finish_attempt(run, task, number, status, error)
            emit(store, run, step, status, {"attempt": number, "reason": error})
            store.set_status(run, status, error)
            return
        # Save the checkpoint and successful attempt in one SQLite transaction.
        done = {"attempt": number, **value["evidence"], "artifacts": value["hashes"]}
        store.finish_attempt(run, task, number, "passed", result=value,
                             audit=[("campaign_activity", {
                                 "kind": step["kind"], "title": step["title"], "actor": identity,
                                 "status": "passed", "origin": "observed", "occurred_at": time.time(),
                                 "evidence": done,
                             })])
    store.set_status(run, "succeeded")


def state(store, record, *, interrupted=False):
    run = record["id"]
    data = campaign(record)
    historical = data["origin"] == "historical"
    attempts = store.attempts(run)
    task_states = []
    files = []
    tournament_data = data["template"] == "research-tournament-v1"
    if tournament_data:
        from . import tournament

        definitions = tournament.tasks(store, run, data)
    else:
        definitions = data["steps"]
    for step in definitions:
        checked = checkpoint(store, run, step["id"])
        tried = [item for item in attempts if item["task"] == step["id"]]
        status = (checked.get("status", "passed") if checked else tried[-1]["status"] if tried
                  else "waiting" if any(checkpoint(store, run, dep) is None for dep in step["depends_on"])
                  else "pending")
        if interrupted and status == "running":
            status = "interrupted"
        identity = tried[-1]["identity"] if tried else None
        represented = (step.get("actor") or ({**identity, "id": tried[-1]["agent"],
                        "kind": "remote_api"} if identity and identity.get("gateway") else None)
                       or ({"id": step["owner"], "kind": "unassigned"}
                           if tournament_data and step["owner"] == "worker" else actor(step["owner"])))
        task_states.append({**step, "status": status, "actor": represented,
                            "evidence": checked["evidence"] if checked else {},
                            "attempts": tried})
        if checked:
            files.extend({"name": name, "sha256": sha, "task": step["id"], "source": checked.get("sources", {}).get(name)}
                         for name, sha in checked["hashes"].items())
    final = checkpoint(store, run, "select" if tournament_data else "verify")
    active = [task for task in task_states if task["status"] == "running" and task["attempts"]]
    budget = {}
    if tournament_data:
        config = record["config"]
        workers = config["workers"] + (store.checkpoint(run, "tournament-community-pool") or [])
        budget = {"worker_limit": config["parallelism"], "remote_budget": config["remote_budget"],
                  "slot_policy": [dict(provider=worker["provider"], model=worker["model"], **store.model_quota(worker))
                                  for worker in workers],
                  "requested_remote": sum(bool(a["identity"] and a["identity"].get("gateway")) for a in attempts)}
    return {"origin": data["origin"], "template": data["template"], "historical": historical,
            "tasks": task_states, "artifacts": files, "verification": final["evidence"] if final else None,
            "repository": data.get("repository"), "replay": store.checkpoint(run, "campaign-replay"),
            "active_agents": len({item["actor"]["id"] for item in active
                                  if item["actor"]["kind"] in ("native", "remote_api")}),
            "active_tasks": len(active), "budget": budget,
            "pause_requested": bool(store.setting("campaign-pause:" + run)) if tournament_data else False}


def artifact(store, record, name):
    for item in state(store, record)["artifacts"]:
        if item["name"] == name:
            saved = checkpoint(store, record["id"], item["task"])
            content = saved["artifacts"][name]
            require(bytes_hash(content) == item["sha256"],
                    "Campaign artifact differs from its recorded hash")
            return {**item, "content": content}
    return None


def bytes_hash(text):
    from hashlib import sha256

    return sha256(text.encode("utf-8")).hexdigest()


def replay(store, record):
    if campaign(record)["template"] == "research-tournament-v1":
        from . import tournament

        return tournament.replay(store, record)
    run = record["id"]
    data = state(store, record)
    require(record["status"] == "succeeded" and not data["historical"], "Only completed tracked campaigns can replay")
    for item in data["artifacts"]:
        artifact(store, record, item["name"])
    actual = verify(checkpoint(store, run, "candidate")["evidence"]["witness"], grid())
    require(actual == data["verification"], "Replay differs from the saved verification result")
    receipt = {"passed": True, "result_sha256": digest(actual), "artifact_count": len(data["artifacts"])}
    if store.checkpoint(run, "campaign-replay") is None:
        store.save(run, "campaign-replay", receipt)
    store.event(run, "replay_passed", {"sha256": receipt["result_sha256"], "origin": "observed"})
    return receipt
