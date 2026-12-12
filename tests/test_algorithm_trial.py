import io
import json
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError

from research_swarm import algorithm_trial, managed
from research_swarm.gateways import provider_error
from research_swarm.model import SwarmError, canonical
from research_swarm.orchestrator import Orchestrator
from research_swarm.store import Store
from research_swarm.verification.algorithm_check import assess
from research_swarm.verification.algorithm_language import execute, parse

SOURCE = """def solve(xs):
    best = 0
    count = 0
    prev = 0
    for x in xs:
        if count and CONDITION:
            count += 1
        else:
            count = 1
        if count > best:
            best = count
        prev = x
    return best
"""


def candidate(problem):
    condition = "x > prev" if problem == "increasing" else "x % 2 != prev % 2"
    return {"source": SOURCE.replace("CONDITION", condition), "counterexample": [2, 0, -2],
            "tests": [{"input": [], "expected": 0}, {"input": [0], "expected": 1},
                      {"input": [-3, 0, 1], "expected": 3}]}


class AlgorithmTests(unittest.TestCase):
    def test_oracle_rejects_wrong_code_tests_and_witnesses(self):
        for problem in algorithm_trial.PROBLEMS:
            answer = candidate(problem)
            report = assess(problem, "candidate", canonical(answer))
            self.assertEqual(report["status"], "verified")
            self.assertEqual(report["metrics"]["exhaustive_inputs"], 1093)
            answer["counterexample"] = [1]
            self.assertEqual(assess(problem, "candidate", canonical(answer))["status"], "rejected")
            answer = candidate(problem)
            answer["source"] = "def solve(xs):\n    return len(xs)"
            self.assertEqual(assess(problem, "candidate", canonical(answer))["status"], "rejected")
            self.assertTrue(assess(problem, "candidate", canonical(answer))["counterexamples"])

    def test_model_program_cannot_open_files_spawn_processes_or_import_code(self):
        for source in ("def solve(xs):\n    return open('/tmp/private')",
                       "def solve(xs):\n    import subprocess\n    return 0",
                       "def solve(xs):\n    return xs.__class__",
                       "def solve(xs):\n    while True:\n        pass",
                       "def solve(xs):\n    xs[0] = 1\n    return 0"):
            with self.subTest(source=source), self.assertRaises(SwarmError):
                parse(source)
        with self.assertRaisesRegex(SwarmError, "iteration limit"):
            execute(parse("def solve(xs):\n    for x in range(10000):\n        pass\n    return 0"), [])

    def test_gateway_error_never_retains_free_form_upstream_text(self):
        raw = json.dumps({"error": {"code": "model_permission_blocked_project", "message": "synthetic-secret"}})
        with HTTPError("https://api.groq.com/openai/v1/models", 403, "Forbidden", {}, io.BytesIO(raw.encode())) as err:
            result = provider_error(err, "catalog")
        self.assertEqual(result.diagnostic["category"], "project_model_permission")
        self.assertNotIn("synthetic-secret", str(result) + repr(result.diagnostic))

    def test_anonymous_revision_only_allows_bounded_public_evidence(self):
        base = algorithm_trial.prompt("increasing", True) + algorithm_trial.PUBLIC_EVIDENCE
        self.assertTrue(algorithm_trial.is_public_prompt(base + '{"input":[-1,0],"expected":2,"observed":1}'))
        self.assertFalse(algorithm_trial.is_public_prompt(base + '{"input":["private"],"expected":2,"observed":1}'))
        self.assertFalse(algorithm_trial.is_public_prompt(base + '{"input":[0],"expected":2,"observed":1,"note":"private"}'))
        self.assertFalse(algorithm_trial.is_public_prompt("private input"))

    def test_multi_provider_revision_and_offline_replay(self):
        settings = {name: managed.settings(name) for name in ("kilo-gateway", "pollinations")}
        workers = [managed.worker_for("kilo-gateway", "example/model:free", ["coding"]),
                   managed.worker_for("pollinations", "openai-fast", ["coding"])]
        solution_calls = []

        def mock(client, resource, body, headers, **kwargs):
            self.assertEqual(headers, {})
            active = next(worker for worker in workers if worker["provider"] == client.service)
            if resource == "/models":
                if client.service == "pollinations":
                    return [{"name": "openai-fast", "tier": "anonymous"}], {}
                return {"data": [{"id": active["route"], "pricing": {"prompt": "0", "completion": "0"}}]}, {}
            prompt = body["messages"][0]["content"]
            if prompt == algorithm_trial.BENCHMARK:
                choice = {"content": canonical({"answer": 2, "source":
                    "def solve(xs):\n    count = 0\n    for x in xs:\n        if x > 0:\n            count += 1\n    return count"})}
            elif prompt == algorithm_trial.TOOL_PROMPT:
                choice = {"tool_calls": [{"function": {"name": "record_integer", "arguments": '{"value":42}'}}]}
            else:
                solution_calls.append((client.service, prompt))
                problem = "increasing" if prompt.startswith("Return the length of the longest contiguous strictly") else "alternating"
                response = candidate(problem)
                if client.service == "kilo-gateway" and "Independent evidence" not in prompt:
                    response["tests"][0]["expected"] = 9
                choice = {"content": canonical(response)}
            return {"model": active["model"], "choices": [{"message": choice}]}, {}

        with (
            tempfile.TemporaryDirectory() as directory,
            closing(Store(Path(directory))) as store,
            patch.object(managed.Managed, "_http", mock),
        ):
            for worker in workers:
                # Isolate fixture rate limits from the benchmark clock. Production
                # limits are still validated in the normalized worker config.
                algorithm_trial.benchmark(store, settings[worker["provider"]], [worker])
            store.db.execute("DELETE FROM model_usage")
            store.db.commit()
            for worker in workers:
                self.assertTrue(algorithm_trial.ready(algorithm_trial.measured(store, worker, settings[worker["provider"]])))
            orchestration = Orchestrator(store)
            run = orchestration.start(algorithm_trial.spec(workers), {
                "workers": workers, "gateways": settings, "parallelism": 10, "cross_gateway_failover": True,
            }, fixture=True)
            orchestration.resume(run)
            status = orchestration.status(run)
            self.assertEqual(status["scientific_verification"]["phase"], "verify1")
            self.assertEqual(status["status"], "succeeded")
            self.assertEqual(set(store.run_metrics(run)["providers"]), set(settings))
            recorded = algorithm_trial.verify_recorded(store, [run])
            self.assertEqual(recorded["decision"]["status"], "verified")
            self.assertEqual({a["provider"] for a in recorded["candidates"] if a["artifact"]}, set(settings))
            self.assertIn("rejected", {a["scientific_status"] for a in recorded["candidates"]})
            before = len(solution_calls)
            self.assertTrue(orchestration.replay(run)["passed"])
            self.assertEqual(len(solution_calls), before)
