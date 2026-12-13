"""Command line entry point and JSON status interface."""

import argparse
import json
import os
import sys
from pathlib import Path

from . import campaign, campaign_history, demo, discovery, experiment, remote_trial
from .config import load_config
from .model import SwarmError, canonical
from .orchestrator import Orchestrator
from .pool import ModelPool
from .store import Store


def _read(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="research-swarm")
    parser.add_argument("--state-dir", type=Path, default=Path(os.getenv("RESEARCH_SWARM_STATE_DIR", ".research-swarm")))
    commands = parser.add_subparsers(dest="command", required=True)
    fixture = commands.add_parser("demo", help="Run the bundled offline benchmark")
    run = commands.add_parser("run", help="Run a task manifest with configured providers")
    run.add_argument("task", type=Path)
    for command in (fixture, run):
        command.add_argument("--config", type=Path, required=command is run)
        command.add_argument("--allow-paid", action="store_true", help="Permit native supervisors that may incur charges")
    resume = commands.add_parser("resume", help="Continue an interrupted or paused run")
    resume.add_argument("--allow-paid", action="store_true", help="Permit native supervisors that may incur charges")
    status = commands.add_parser("status", help="Show run state and task attempts as JSON")
    logs = commands.add_parser("logs", help="Print sequential structured events as JSON Lines")
    replay = commands.add_parser("replay", help="Re-run the deterministic checks against the published result")
    for command in (resume, status, logs, replay):
        command.add_argument("run_id")
    commands.add_parser("history", help="List experiments as JSON")
    serve = commands.add_parser("serve", help="Start the local web dashboard")
    serve.add_argument("--port", type=int, default=8765)
    serve.add_argument("--config", type=Path, help="Optional live provider configuration")
    serve.add_argument("--catalog-url", help="Optional host-accessible OmniRoute /v1 URL for catalog discovery")
    serve.add_argument("--allow-paid", action="store_true", help="Allow individually approved native supervisor runs")
    serve.add_argument("--research-repo", type=Path, help="Local research archive used for campaign context")
    serve.add_argument("--experiment-image", help="An installed verifier image for bounded campaign code experiments")
    serve.add_argument("--cached-providers", action="store_true", help="Use saved provider observations without startup probes")
    for command in (serve, resume):
        command.add_argument("--colab-python", type=Path, help="Absolute interpreter for the tested official Colab CLI")
    import_campaign = commands.add_parser("campaign-import", help="Import pinned December pilot evidence as historical")
    import_campaign.add_argument("--repo", type=Path, required=True, help="Local checkout containing the pilot commit")
    record_git = commands.add_parser("campaign-record-git", help="Attach a real local research Git revision")
    record_git.add_argument("run_id")
    record_git.add_argument("--repo", type=Path, required=True)
    record_git.add_argument("--ref", default="HEAD")
    pool = commands.add_parser("pool", help="Discover pinned free models and optionally benchmark them")
    trial = commands.add_parser("experiment", help="Run the independent three-model coding trial")
    for command in (pool, trial):
        command.add_argument("--config", type=Path, required=True)
        command.add_argument("--benchmark", action="store_true", help="Run tool, JSON, and isolated coding probes")
    trial.add_argument("--allow-paid", action="store_true", help="Opt in to native supervisor execution")
    keyless = commands.add_parser("remote-trial", help="Benchmark and verify actual hosted, anonymous AI Horde models")
    keyless.add_argument("--workers", type=int, choices=remote_trial.LIMITS, default=10)
    algorithm = commands.add_parser("algorithm-trial", help="Run a verified coding trial with previously benchmarked anonymous APIs")
    algorithm.add_argument("--workers", type=int, choices=remote_trial.LIMITS, default=10)
    recorded = commands.add_parser("algorithm-evidence", help="Reverify attributable solutions from settled coding trials")
    recorded.add_argument("runs", nargs="+")
    native = commands.add_parser("supervisor-trial", help="Run both CLI supervisors on one verified public math assignment")
    native.add_argument("--codex-model", default="gpt-6.2-sol", help="Exact model available under your Codex login")
    native.add_argument("--worker-model", action="append", help="Pin one or two benchmarked free worker models in order")
    for command in (fixture, run, resume, serve, trial, native):
        command.add_argument("--allow-subscription", action="store_true",
                             help="Use included first-party CLI allowance. Confirm paid credits, overages and auto-reload are disabled.")
    commands.add_parser("discovery-trial", help="Retrieve literature and run the bounded research discovery acceptance")
    discovery_report = commands.add_parser("discovery-report", help="Render the cited report from a verified discovery run")
    discovery_report.add_argument("run_id")

    from .verification.cli import add_parser as add_verify_parser, run as run_verify

    add_verify_parser(commands)
    args = parser.parse_args(argv)
    if getattr(args, "allow_subscription", False) and getattr(args, "allow_paid", False):
        parser.error("Choose either --allow-subscription or --allow-paid")
    store = None
    try:
        if args.command == "verify":
            return run_verify(args, args.state_dir)
        if args.command == "serve":
            from .dashboard import Dashboard, make_server
            from .secrets import local_store
            from .runtime import Docker

            dashboard = Dashboard(
                args.state_dir, _read(args.config) if args.config else None,
                allow_paid=args.allow_paid, catalog_url=args.catalog_url,
                secrets=local_store(args.state_dir),
                allow_subscription=args.allow_subscription,
                colab_python=args.colab_python,
                research_repo=args.research_repo,
                experiment_image=Docker().image_id(args.experiment_image) if args.experiment_image else None,
            )
            if not args.cached_providers:
                dashboard.onboarding_pool.submit(dashboard.inspect_keyless)
            try:
                with make_server(dashboard, args.port) as server:
                    dashboard.recover_campaigns()
                    print(f"Research Swarm dashboard at http://127.0.0.1:{server.server_port}", flush=True)
                    server.serve_forever()
            except KeyboardInterrupt:
                return 0
            finally:
                dashboard.close()
            return 0
        store = Store(args.state_dir)
        swarm = Orchestrator(store, colab_python=getattr(args, "colab_python", None))
        if args.command == "campaign-import":
            print(canonical({"id": campaign_history.import_pilot(store, args.repo), "origin": "historical"}))
        elif args.command == "campaign-record-git":
            print(canonical(campaign_history.record_git(store, args.run_id, args.repo, args.ref)))
        elif args.command == "supervisor-trial":
            from . import provider_pool
            from .model import require

            require(args.allow_subscription, "Confirm included allowance with --allow-subscription before starting this trial")
            available = provider_pool.configuration(store, {"aihorde": remote_trial.GATEWAY}, public=True)
            workers = [row for row in available["workers"] if store.available_model_slots(row)]
            require(bool(workers), "The supervisor trial needs a currently benchmarked free math route")
            reliability = store.reliability()
            if args.worker_model:
                by_model = {row["model"]: row for row in workers}
                require(1 <= len(set(args.worker_model)) == len(args.worker_model) <= 2
                        and all(model in by_model for model in args.worker_model),
                        "Pin one or two distinct benchmarked workers with available capacity")
                workers = [by_model[model] for model in args.worker_model]
            else:
                workers = sorted(workers, key=lambda row: -reliability.get(row["id"], (0, 0, 0))[0])[:2]
            config = {**available, "workers": workers, "parallelism": 1, "supervisors": {
                "claude": {"auth": "session", "model": "claude-sonnet-4-6"},
                "codex": {"auth": "session", "model": args.codex_model},
            }}
            run_id = swarm.start(remote_trial.spec(workers, supervisor_trial=True), config,
                                 fixture=True, allow_subscription=True)
            print(canonical({"run": run_id, "event": "run_created"}), file=sys.stderr, flush=True)
            swarm.resume(run_id, allow_subscription=True)
            print(canonical(swarm.status(run_id)))
        elif args.command == "discovery-trial":
            from . import managed

            providers = {"aihorde": remote_trial.GATEWAY, **{
                name: managed.settings(name) for name, policy in managed.SERVICES.items() if policy.get("anonymous")
            }}
            run_id = discovery.start(store, providers)
            print(canonical({"run": run_id, "event": "run_created"}), file=sys.stderr, flush=True)
            swarm.resume(run_id)
            print(canonical(swarm.status(run_id)))
        elif args.command == "discovery-report":
            from .dashboard import Dashboard
            from .model import require

            run = store.run(args.run_id)
            require(discovery.matches(run["spec"]), "Run is not a research discovery experiment")
            outputs = {name: Dashboard.artifact(store, run, name)["content"] for name in run["spec"]["outputs"]}
            print(discovery.report(run["spec"], outputs), end="")
        elif args.command == "algorithm-evidence":
            from .algorithm_trial import verify_recorded

            result = verify_recorded(store, args.runs)
            print(canonical({key: result[key] for key in ("id", "source_runs", "candidates", "summary")}))
        elif args.command == "algorithm-trial":
            from . import algorithm_trial, managed, provider_pool
            from .model import require

            providers = {"aihorde": remote_trial.GATEWAY, **{
                name: managed.settings(name) for name, policy in managed.SERVICES.items() if policy.get("anonymous")
            }}
            raw = provider_pool.algorithm_configuration(store, providers, args.workers)
            require(len(raw["gateways"]) >= 2, "Benchmark two reachable anonymous providers in the dashboard first")
            run_id = swarm.start(algorithm_trial.spec(raw["workers"]), raw, fixture=True)
            print(canonical({"run": run_id, "event": "run_created"}), file=sys.stderr, flush=True)
            swarm.resume(run_id)
            print(canonical(swarm.status(run_id)))
        elif args.command == "remote-trial":
            spec, raw = remote_trial.prepare(store, args.workers)
            run_id = swarm.start(spec, raw, fixture=True)
            print(canonical({"run": run_id, "event": "run_created"}), file=sys.stderr, flush=True)
            swarm.resume(run_id)
            print(canonical(swarm.status(run_id)))
        elif args.command in ("pool", "experiment"):
            raw = _read(args.config)
            config = load_config(raw, fixture=True, allow_paid=True)
            if not config["gateways"]:
                raise SwarmError("Configure at least one strict gateway")
            model_pool = ModelPool(store, config)
            state = model_pool.measure() if args.benchmark else model_pool.discover()
            if args.command == "pool":
                print(canonical(state))
            else:
                candidates = model_pool.candidates()
                ready = sorted(
                    (worker for worker in config["workers"] if worker["id"] in candidates
                     and "coding" in worker["capabilities"]),
                    key=lambda worker: (worker["gateway"] != config["primary_gateway"], -worker.get("priority", 0),
                                        worker["id"]),
                )
                spec = experiment.spec(ready)
                run_id = swarm.start(spec, raw, fixture=True, allow_paid=args.allow_paid,
                                     allow_subscription=args.allow_subscription)
                print(canonical({"run": run_id, "event": "run_created"}), file=sys.stderr, flush=True)
                swarm.resume(run_id, allow_paid=args.allow_paid, allow_subscription=args.allow_subscription)
                print(canonical(swarm.status(run_id)))
        elif args.command in ("demo", "run"):
            is_demo = args.command == "demo"
            run_id = swarm.start(
                demo.SPEC if is_demo else _read(args.task), _read(args.config) if args.config else {},
                fixture=is_demo, allow_paid=args.allow_paid, allow_subscription=args.allow_subscription,
            )
            print(canonical({"run": run_id, "event": "run_created"}), file=sys.stderr, flush=True)
            swarm.resume(run_id, allow_paid=args.allow_paid, allow_subscription=args.allow_subscription)
            print(canonical(swarm.status(run_id)))
        elif args.command == "resume":
            swarm.resume(args.run_id, allow_paid=args.allow_paid, allow_subscription=args.allow_subscription)
            print(canonical(swarm.status(args.run_id)))
        elif args.command == "status":
            print(canonical(swarm.status(args.run_id)))
        elif args.command == "logs":
            for event in store.events(args.run_id):
                print(canonical(event))
        elif args.command == "replay":
            print(canonical(swarm.replay(args.run_id)))
        else:
            print(canonical(store.history()))
        return 0
    except (SwarmError, OSError, ValueError) as exc:
        print(canonical({"error": str(exc)}), file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print(canonical({"error": "Interrupted. Resume with the run ID."}), file=sys.stderr)
        return 130
    finally:
        if store is not None:
            store.close()
