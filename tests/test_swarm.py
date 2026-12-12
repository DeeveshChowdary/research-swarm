import copy
import json
import os
import sys
import tempfile
import time
import unittest
from collections import Counter
from pathlib import Path
from unittest.mock import Mock, patch

from research_swarm import demo
from research_swarm.config import load_config
from research_swarm.model import SwarmError, validate_plan, validate_spec
from research_swarm.orchestrator import Orchestrator, select_worker
from research_swarm.runtime import Docker, ProcessResult, _process, capture_files
from research_swarm.store import Store
from research_swarm.verify import verify


class SwarmTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.store = Store(self.root)
        self.addCleanup(self.store.close)
        self.swarm = Orchestrator(self.store)

    def test_end_to_end_retry_scope_and_reproducibility(self):
        run = self.swarm.start(demo.SPEC, {}, fixture=True)
        self.swarm.resume(run)
        status = self.swarm.status(run)
        self.assertEqual(status["status"], "succeeded")
        attempts = self.store.attempts(run)
        self.assertEqual({a["agent"] for a in attempts if a["status"] == "passed"},
                         {"mock-python", "mock-math", "mock-bench"})
        self.assertEqual([(a["agent"], a["status"]) for a in attempts if a["task"] == "moments"],
                         [("mock-flaky", "unavailable"), ("mock-python", "passed")])
        workspaces = [self.root / run / a["workspace"] for a in attempts]
        self.assertEqual(len(set(workspaces)), len(attempts))
        by_task = {a["task"]: self.root / run / a["workspace"] for a in attempts}
        self.assertFalse((by_task["benchmark"] / "moments.py").exists())
        self.assertTrue((by_task["spread"] / "moments.py").is_file())
        self.assertFalse((by_task["spread"] / "check_math.py").exists())
        event_log = list(self.store.events(run))
        self.assertLess(
            next(e["seq"] for e in event_log if e["event"] == "attempt_started" and e["task"] == "benchmark"),
            next(e["seq"] for e in event_log if e["event"] == "attempt_unavailable"),
        )
        self.assertTrue(self.store.checkpoint(run, "plan-review:codex")["approve"])
        self.assertNotEqual(self.store.checkpoint(run, "plan:claude"), self.store.checkpoint(run, "plan:codex"))
        self.assertEqual({self.store.checkpoint(run, f"result-review:{a}")["approve"] for a in ("claude", "codex")}, {True})
        self.assertEqual(self.swarm.replay(run), status["verification"])
        second = self.swarm.start(demo.SPEC, {}, fixture=True)
        self.swarm.resume(second)
        self.assertEqual(self.swarm.status(second)["verification"], status["verification"])
        self.assertEqual([item["id"] for item in self.store.history()], [second, run])

    def test_resume_retains_checkpoints_and_restarts_interrupted_attempt(self):
        run = self.swarm.start(demo.SPEC, {}, fixture=True)
        with patch("research_swarm.orchestrator._attempt", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                self.swarm.resume(run)
        self.assertEqual(self.swarm.status(run)["status"], "running")
        self.assertTrue(self.store.checkpoint(run, "plan"))
        self.assertTrue(all(a["status"] == "running" for a in self.store.attempts(run)))
        self.swarm.resume(run)
        attempts = self.store.attempts(run)
        self.assertEqual(sum(a["status"] == "interrupted" for a in attempts), 2)
        self.assertEqual(self.swarm.status(run)["status"], "succeeded")
        self.assertEqual(
            sum(e["event"] == "stage_started" and e.get("name") == "plan:claude" for e in self.store.events(run)), 1,
        )

    def test_resume_rejects_concurrent_runner(self):
        run = self.swarm.start(demo.SPEC, {}, fixture=True)
        with self.store.lock(run):
            with self.assertRaisesRegex(SwarmError, "already active"):
                self.swarm.resume(run)

    def test_replay_rejects_changed_export(self):
        run = self.swarm.start(demo.SPEC, {}, fixture=True)
        self.swarm.resume(run)
        (Path(self.swarm.status(run)["path"]) / "artifacts" / "moments.py").write_text("x = 1\n")
        with self.assertRaisesRegex(SwarmError, "recorded hashes"):
            self.swarm.replay(run)
        self.assertEqual(list(self.store.events(run))[-1]["event"], "replay_failed")

    def test_exhausted_retry_budget_blocks_dependents(self):
        config = {"workers": [worker for worker in demo.WORKERS if worker["id"] != "mock-python"]}
        run = self.swarm.start(demo.SPEC, config, fixture=True)
        with self.assertRaisesRegex(SwarmError, "Retry budget exhausted"):
            self.swarm.resume(run)
        status = self.swarm.status(run)
        self.assertEqual(status["status"], "failed")
        tasks = {task["id"]: task for task in status["tasks"]}
        self.assertEqual(len(tasks["moments"]["attempts"]), 3)
        self.assertEqual(tasks["spread"]["status"], "blocked")
        self.assertEqual(tasks["benchmark"]["status"], "passed")
        self.assertIsNone(status["path"])

    def test_review_rejects_and_never_publishes(self):
        original = demo.review

        def review(agent, stage, value):
            if stage == "result" and agent == "codex":
                return {"approve": False, "reason": "Fixture veto"}
            return original(agent, stage, value)

        run = self.swarm.start(demo.SPEC, {}, fixture=True)
        with patch("research_swarm.demo.review", side_effect=review):
            with self.assertRaisesRegex(SwarmError, "supervisor rejected"):
                self.swarm.resume(run)
        self.assertTrue(self.swarm.status(run)["verification"]["passed"])
        self.assertFalse((self.root / run / "published").exists())

    def test_live_roles_and_free_worker_protocol(self):
        docker = Mock()
        docker.image_id.side_effect = lambda image: image
        swarm = Orchestrator(self.store, docker)
        spec = {
            "objective": "Build a greeting and a test", "outputs": ["greeting.py", "note.txt", "test_greeting.py"],
            "verification_inputs": {"private.txt": "private check data"},
            "checks": [{"id": "smoke", "kind": "test", "argv": ["python", "test_greeting.py"]}],
        }
        plan = {"tasks": [
            {"id": "greeting", "instruction": "Create greeting", "capability": "python",
             "depends_on": [], "outputs": ["greeting.py"]},
            {"id": "note", "instruction": "Explain", "executor": "claude", "capability": "writing",
             "depends_on": [], "outputs": ["note.txt"]},
            {"id": "test", "instruction": "Add test", "executor": "codex", "capability": "python",
             "depends_on": ["greeting"], "outputs": ["test_greeting.py"]},
        ]}
        config = {
            "workers": [{"id": "free-python", "capabilities": ["python"], "route": "groq/python-free",
                         "gateway": "omni", "provider": "groq", "model": "python-free", "cost": "free"}],
            "supervisors": {
                "claude": {"image": "claude-image", "model": "model-one", "key_env": "CLAUDE_TEST"},
                "codex": {"image": "codex-image", "model": "model-two", "key_env": "CODEX_TEST"},
            },
            "gateways": {"omni": {
                "kind": "omniroute", "strict_pinning": True,
                "base_url": "http://omniroute:20128/v1", "key_env": "ROUTER_TEST", "free_only": True,
                "network": "gateway-network", "image": "worker-image", "simulation": True,
            }},
            "verifier_image": "verifier-image",
        }

        def respond(image, argv, cwd, timeout, **kwargs):
            if image == "verifier-image":
                self.assertEqual(kwargs, {})
                self.assertTrue((cwd / "private.txt").is_file())
                return ProcessResult(0, "")
            self.assertNotIn("private check data", kwargs["stdin"])
            if image == "worker-image":
                request = json.loads(kwargs["stdin"])
                self.assertEqual(request["route"], "groq/python-free")
                self.assertEqual(kwargs["env"], {
                    "SWARM_GATEWAY_TOKEN": "router", "SWARM_GATEWAY_URL": "http://omniroute:20128/v1",
                })
                (cwd / "greeting.py").write_text("greeting = 'hello'\n")
                call = {"gateway": "omni", "provider": "groq", "model": "python-free",
                        "route": "groq/python-free", "observed": {"provider": "groq", "model": "python-free"},
                        "status": "passed", "quota": {}}
                return ProcessResult(0, json.dumps({"gateway_call": call}) + '\n{"tool":"write_file","passed":true}\n')
            payload = json.loads(kwargs["stdin"].split("Input data:\n", 1)[1])
            if kwargs["stdin"].startswith("Plan and delegate"):
                modified = copy.deepcopy(plan)
                if payload["revision"]:
                    modified["tasks"][1]["instruction"] = "Explain with evidence"
                return ProcessResult(0, json.dumps(modified))
            if kwargs["stdin"].startswith("Independently review"):
                if image == "codex-image" and "plan" in payload and payload["plan"]["tasks"][1]["instruction"] == "Explain":
                    return ProcessResult(0, '{"approve":false,"reason":"Add evidence to the note"}')
                if image == "codex-image" and "result" in payload and not payload["result"]["previous_revisions"]:
                    return ProcessResult(0, '{"approve":false,"reason":"Explain verification","revisions":{"note":"Cite the smoke check."}}')
                return ProcessResult(0, '{"approve":true,"reason":"Approved in fixture"}')
            if image == "claude-image":
                self.assertEqual(kwargs["env"], {"ANTHROPIC_API_KEY": "claude"})
                text = "A verified greeting." if payload["assignment"].get("revision") else "A greeting."
                return ProcessResult(0, json.dumps({"files": {"note.txt": text}}))
            self.assertEqual(kwargs["env"], {"CODEX_API_KEY": "codex"})
            return ProcessResult(0, '{"files":{"test_greeting.py":"from greeting import greeting"}}')

        docker.run.side_effect = respond
        with self.assertRaisesRegex(SwarmError, "--allow-paid"):
            swarm.start(spec, config)
        docker.image_id.assert_not_called()
        run = swarm.start(spec, config, allow_paid=True)
        with self.assertRaisesRegex(SwarmError, "--allow-paid"):
            swarm.resume(run)
        with patch.dict(os.environ, {"CLAUDE_TEST": "claude", "CODEX_TEST": "codex", "ROUTER_TEST": "router"}), patch(
            "research_swarm.orchestrator.ModelPool.candidates", return_value={"free-python": {"context_limit": 8192}},
        ):
            swarm.resume(run, allow_paid=True)
        self.assertEqual(swarm.status(run)["status"], "succeeded")
        self.assertEqual({a["agent"] for a in self.store.attempts(run)}, {"claude", "codex", "free-python"})
        self.assertEqual(sum(e["event"] == "tool_completed" for e in self.store.events(run)), 1)
        self.assertEqual(sum(e["event"] == "supervisor_disagreement" for e in self.store.events(run)), 2)
        self.assertEqual(sum(e["event"] == "supervisor_agreement" for e in self.store.events(run)), 2)
        self.assertEqual(self.store.checkpoint(run, "output:note:revision")["note.txt"], "A verified greeting.")
        self.assertTrue(all(a["identity"] for a in self.store.attempts(run)))
        self.assertTrue(swarm.replay(run)["passed"])


class GuardTests(unittest.TestCase):
    def test_dag_rejects_cycle_and_undeclared_output(self):
        plan = copy.deepcopy(demo.PLAN)
        plan["tasks"][0]["depends_on"] = ["spread"]
        with self.assertRaisesRegex(SwarmError, "cycle"):
            validate_plan(plan, demo.SPEC, {"python", "math", "benchmark"})
        plan = copy.deepcopy(demo.PLAN)
        plan["tasks"][0]["outputs"] = ["extra.py"]
        with self.assertRaisesRegex(SwarmError, "exactly once"):
            validate_plan(plan, demo.SPEC, {"python", "math", "benchmark"})

    def test_unsafe_or_colliding_paths(self):
        for outputs in (["../evil"], ["x", "X/other"], ["A", "a"], ["a/.git/config"]):
            with self.subTest(outputs=outputs), self.assertRaises(SwarmError):
                validate_spec({**demo.SPEC, "outputs": outputs})

    def test_symlink_and_fifo_are_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "input").write_text("protected")
            (root / "link").symlink_to("input")
            os.mkfifo(root / "pipe")
            for name in ("link", "pipe"):
                with self.assertRaisesRegex(SwarmError, "regular file"):
                    capture_files(root, [name])

    def test_selection_uses_reliability_capacity_and_cooldown(self):
        workers = [
            {"id": name, "capabilities": caps}
            for name, caps in (("a", ["python"]), ("b", ["python"]), ("c", ["math"]))
        ]
        task = {"capability": "python"}
        stats = {"a": (9, 12, 0), "b": (4, 4, 0), "c": (100, 101, 0)}
        self.assertEqual(select_worker(task, workers, stats, [], Counter())["id"], "b")
        self.assertEqual(select_worker(task, workers, stats, [], Counter(b=1))["id"], "a")
        stats["b"] = (4, 4, time.time())
        self.assertEqual(select_worker(task, workers, stats, [], Counter())["id"], "a")

    def test_gateway_rejects_unapproved_and_auto_routes(self):
        raw = {
            "workers": [{"id": "worker", "capabilities": ["python"], "route": "free"}],
            "omniroute": {"base_url": "http://gateway:20128/v1", "free_only": True, "free_routes": ["other"],
                          "key_env": "GATEWAY", "network": "gateway", "image": "worker"},
            "verifier_image": "verifier",
        }
        with self.assertRaisesRegex(SwarmError, "allowlisted"):
            load_config(raw, fixture=True, allow_paid=True)
        raw["omniroute"]["free_routes"] = ["auto/cheap", "free"]
        with self.assertRaisesRegex(SwarmError, "explicit free-only"):
            load_config(raw, fixture=True, allow_paid=True)
        raw["omniroute"]["free_only"] = False
        with self.assertRaisesRegex(SwarmError, "dedicated free-only"):
            load_config(raw, fixture=True, allow_paid=True)

    def test_verification_fails_nondeterminism_and_metrics(self):
        docker = Mock()
        docker.run.side_effect = [ProcessResult(0, '{"score":1}'), ProcessResult(0, '{"score":2}')]
        spec = validate_spec({
            "objective": "Try a measured run", "outputs": ["x"],
            "checks": [{"id": "measure", "kind": "benchmark", "argv": ["example"], "metrics": {"score": {"max": 1}}}],
        })
        with tempfile.TemporaryDirectory() as directory:
            result = verify(spec, {"x": "data"}, Path(directory), docker, "image", log=Mock(), label="verify")
        self.assertFalse(result["passed"])
        self.assertIn("Metric out of bounds", result["checks"][0]["errors"][0])
        self.assertIn("fresh workspaces", result["checks"][0]["errors"][1])

    def test_timeout_and_docker_isolation_arguments(self):
        with tempfile.TemporaryDirectory() as root:
            with self.assertRaisesRegex(SwarmError, "timed out"):
                _process([sys.executable, "-c", "import time; time.sleep(5)"], Path(root), {}, 1)
            with patch("research_swarm.runtime._process", return_value=ProcessResult(0, "")) as launch:
                Docker().run("sha256:test", ["python", "check.py"], Path(root), 5)
                args, kwargs = launch.call_args
        command = args[0]
        self.assertEqual(command[command.index("--network") + 1], "none")
        self.assertIn("--read-only", command)
        self.assertIn("--pull=never", command)
        self.assertEqual(command.count("--mount"), 1)
        self.assertTrue(kwargs["capture_stderr"])


if __name__ == "__main__":
    unittest.main()
