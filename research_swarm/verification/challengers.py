"""Acquire inputs from an attributable model independent of a candidate's producer."""

from dataclasses import asdict

from ..gateways import adapter, assignment, identity
from ..model import SUPERVISORS, SwarmError, canonical
from ..pool import ModelPool
from .integration import code_task, in_domain
from .workflow import GatewayClient, ModelChallenger, independent


class SupervisorClient:
    def __init__(self, agents, label: str, model: dict):
        self.agents, self.label, self.identity = agents, label, model

    def complete(self, system: str, prompt: str) -> str:
        return canonical(self.agents.challenge(self.label, system, prompt))


def acquire(store, run, agents, config, spec, outputs, plan, *, prior=None, previous_reports=()) -> dict:
    """Checkpointable challenge inputs. Neither challenger nor proposer supplies the oracle."""
    previous = prior or {}
    failures = {report["subject"]: report["counterexamples"] for report in previous_reports}
    output_tasks = {output: task["id"] for task in plan["tasks"] for output in task["outputs"]}
    attempts = store.attempts(run)
    packets = {}
    for check in spec.get("scientific_checks", []):
        if check["kind"] != "code":
            continue
        name = check["id"]
        task_id = output_tasks[check["output"]]
        producer = next((row["identity"] for row in reversed(attempts)
                         if row["task"] == task_id and row["status"] == "passed"), None)
        old = previous.get(name, {})
        counterexamples = [{"input": row["input"]} for row in failures.get(name, [])]
        regression = [row["input"] for row in counterexamples if in_domain(row["input"], check["arguments"])]
        packet = {"producer": producer, "challenger": None, "cases": [], "regression": regression}
        packets[name] = packet
        if not producer:
            continue
        task, proposal = code_task(check, spec, outputs, producer)
        for target, client, worker in routes(agents, store, config, producer, len(packets)):
            calls = []
            reservation = store.reserve_model(worker, 1) if worker else None
            if worker and reservation is None:
                continue
            if worker:
                client.audit = calls.append
            try:
                found = ModelChallenger(client).challenge(task, proposal, counterexamples)
                cases = [asdict(case) for case in found if in_domain(case.args, check["arguments"])]
                if not cases:
                    raise SwarmError("Independent challenger returned no usable in-domain inputs")
                if old.get("challenger") and independent(producer, old["challenger"]):
                    cases = old["cases"] + cases
                packet.update(challenger=target, cases=list({canonical(case["args"]): case for case in cases}.values()))
                store.event(run, "challenge_passed", {"check": name, "identity": target, "cases": len(cases)})
                break
            except (SwarmError, AttributeError, ValueError, TypeError, KeyError, IndexError) as exc:
                error = str(exc) if isinstance(exc, SwarmError) else "Invalid challenger completion"
                store.event(run, "challenge_failed", {"check": name, "identity": target, "error": error})
            finally:
                for call in calls:
                    store.event(run, "gateway_call", {"check": name, "role": "challenger", **call})
                if reservation:
                    retry = max((call["quota"].get("retry_after", 0) for call in calls), default=0)
                    store.finish_model(reservation[0], len(calls) if calls else None, retry)
    return packets


def routes(agents, store, config, producer, index):
    labels = SUPERVISORS if index % 2 else tuple(reversed(SUPERVISORS))
    for label in labels:
        settings = config["supervisors"].get(label)
        if settings:
            target = {"provider": "anthropic" if label == "claude" else "openai",
                      "model": settings["model"], "supervisor": label, "attribution": "requested-cli-model"}
            if independent(producer, target):
                yield target, SupervisorClient(agents, label, target), None
    pool = ModelPool(store, config)
    ready = pool.candidates()
    if not ready and config.get("gateways"):
        ready = pool.candidates(refresh=True)
    options = [worker for worker in config["workers"] if worker["id"] in ready and independent(producer, worker)]
    options.sort(key=lambda worker: (
        worker["gateway"] != config["primary_gateway"], -worker.get("priority", 0),
        -(ready[worker["id"]]["successes"] + 1) / (ready[worker["id"]]["attempts"] + 2),
        worker["id"],
    ))
    seen = set()
    for worker in options:
        pair = identity(worker)
        if pair in seen:
            continue
        seen.add(pair)
        gateway = config["gateways"][worker["gateway"]]
        yield assignment(worker), GatewayClient(adapter(gateway, catalog=True), worker), worker
