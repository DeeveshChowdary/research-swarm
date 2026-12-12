"""`research-swarm verify ...`: the command-line front of the verification subsystem.

    verify demo                 LIS demo: a subtly wrong implementation, a correct competitor, an approving model
    verify suite [--splits]     adversarial benchmark with detection metrics (writes suite.json and one run per artifact)
    verify mutation             mutation analysis of the test-generation strategies
    verify artifact FILE        verify one JSON artifact with its contract and store the result
    verify replay RUN_ID        re-execute the stored counterexamples and examples in the sandbox
    verify list                 stored runs as JSON

Results live in `<state-dir>/verification`, which is where the dashboard reads them.
"""

from __future__ import annotations

import json
from pathlib import Path

from ..model import SwarmError, canonical
from .store import ReportStore, replay_checks


def add_parser(commands) -> None:
    verify = commands.add_parser("verify", help="Correctness and scientific verification")
    sub = verify.add_subparsers(dest="verify_command", required=True)
    sub.add_parser("demo", help="Run the LIS demo (no network, no credentials)")
    suite = sub.add_parser("suite", help="Run the adversarial benchmark")
    suite.add_argument("--splits", default="dev,heldout", help="Comma separated: dev, heldout")
    mutation = sub.add_parser("mutation", help="Mutation analysis of test-generation strategies")
    mutation.add_argument("--per-implementation", type=int, default=6)
    artifact = sub.add_parser("artifact", help="Verify one JSON artifact")
    artifact.add_argument("file", type=Path)
    replay = sub.add_parser("replay", help="Re-run the stored counterexamples of a run")
    replay.add_argument("run_id")
    sub.add_parser("list", help="List stored verification runs")


def run(args, state_dir: Path) -> int:
    root = Path(state_dir) / "verification"
    store = ReportStore(root)
    command = args.verify_command
    if command == "demo":
        from . import demo_lis
        return demo_lis.main(str(root))
    if command == "suite":
        from . import suite
        return suite.main(str(root), tuple(part for part in args.splits.split(",") if part))
    if command == "mutation":
        from . import mutation
        return mutation.main(str(root), args.per_implementation)
    if command == "artifact":
        from .workflow import evaluate_artifact
        artifact = json.loads(args.file.read_text())
        record = evaluate_artifact(artifact, title=args.file.name)
        record["group"] = "artifact"
        store.save_evaluation(record, {"artifact": artifact})
        print(canonical({"id": record["id"], **{k: record["summary"][k] for k in ("status", "assurance", "tests_passed", "tests_failed",
                                                                                      "counterexamples", "evidence_quality")}}))
        return 0 if record["summary"]["status"] == "verified" else 2
    if command == "replay":
        record = store.get(args.run_id)
        if record.get("group") == "swarm":
            raise SwarmError(f"Replay this swarm's final evidence with research-swarm replay {record['run_id']}")
        path = root / "runs" / args.run_id / "replay.json"
        if not path.is_file():
            raise SwarmError(f"No replay material for {args.run_id}")
        checks = replay_checks(json.loads(path.read_text()))
        for check in checks:
            print(canonical({k: check[k] for k in ("id", "origin", "input", "expected", "observed", "passed")}))
        failed = [c for c in checks if not c["passed"]]
        print(canonical({"run": args.run_id, "cases": len(checks), "failed": len(failed)}))
        return 1 if failed else 0
    print(canonical({"runs": store.list()}))
    return 0
