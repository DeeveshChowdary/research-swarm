"""Command line entry point and JSON status interface."""

import argparse
import json
import os
import sys
from pathlib import Path

from . import demo
from .model import SwarmError, canonical
from .orchestrator import Orchestrator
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

    args = parser.parse_args(argv)
    store = None
    try:
        store = Store(args.state_dir)
        swarm = Orchestrator(store)
        if args.command in ("demo", "run"):
            is_demo = args.command == "demo"
            run_id = swarm.start(
                demo.SPEC if is_demo else _read(args.task), _read(args.config) if args.config else {},
                fixture=is_demo, allow_paid=args.allow_paid,
            )
            print(canonical({"run": run_id, "event": "run_created"}), file=sys.stderr, flush=True)
            swarm.resume(run_id, allow_paid=args.allow_paid)
            print(canonical(swarm.status(run_id)))
        elif args.command == "resume":
            swarm.resume(args.run_id, allow_paid=args.allow_paid)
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
