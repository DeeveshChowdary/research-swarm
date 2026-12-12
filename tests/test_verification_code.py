import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from research_swarm.verification import (AcceptancePolicy, Args, CodeSpec, CodeVerifier, GatewayClient, Implementation, Ints, ListOf,
                                         Property, ReportStore, Sandbox, ScriptedClient, VerificationWorkflow)
from research_swarm.verification import demo_lis
from research_swarm.verification.generators import Sorted
from research_swarm.verification.store import replay_checks
from research_swarm.verification.workflow import ModelChallenger, ModelWorker, Task

ROOT = Path(__file__).parents[1]


def impl(source, name="candidate", function="lis"):
    return Implementation(name, {"solution.py": source}, function=function)


class SandboxTests(unittest.TestCase):
    def setUp(self):
        self.sandbox = Sandbox()

    def test_environment_has_no_credentials(self):
        os.environ["SWARM_FAKE_SECRET"] = "hunter2"
        self.addCleanup(os.environ.pop, "SWARM_FAKE_SECRET", None)
        run = self.sandbox.run_python({"main.py": "import os\nprint(sorted(os.environ))\n"}, "main.py")
        self.assertNotIn("SWARM_FAKE_SECRET", run.stdout)
        run = self.sandbox.run_python({"main.py": "import os\nprint(os.environ.get('HOME'))\n"}, "main.py")
        self.assertNotEqual(run.stdout.strip(), str(Path.home()))

    def test_network_is_refused(self):
        run = self.sandbox.run_python({"main.py": "import socket\nsocket.create_connection(('example.com', 80))\n"}, "main.py")
        self.assertTrue(run.violations)

    def test_subprocess_is_refused(self):
        run = self.sandbox.run_python({"main.py": "import subprocess\nsubprocess.run(['echo', 'x'])\n"}, "main.py")
        self.assertTrue(run.violations)

    def test_writes_outside_the_work_directory_are_refused(self):
        target = Path(tempfile.gettempdir()) / "swarm-escape-test"
        target.unlink(missing_ok=True)
        run = self.sandbox.run_python({"main.py": f"open({str(target)!r}, 'w').write('x')\n"}, "main.py")
        self.assertFalse(target.exists())
        self.assertTrue(run.violations or run.returncode)

    def test_infinite_loop_times_out(self):
        run = self.sandbox.run_python({"main.py": "while True:\n    pass\n"}, "main.py", timeout=1)
        self.assertTrue(run.timed_out)

    def test_reports_weak_isolation_honestly(self):
        self.assertEqual(self.sandbox.describe()["isolation"], "restricted")


class CodeContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.verifier = CodeVerifier()
        cls.spec = demo_lis.build_spec()

    def verify(self, source, **kwargs):
        report, bundle = self.verifier.verify(self.spec, impl(source), **kwargs)
        return report

    def test_buggy_solution_passes_examples_but_is_rejected(self):
        examples_only, _ = self.verifier.verify(self.spec, impl(demo_lis.PATIENCE_BUGGY), strategies=("examples",))
        self.assertNotEqual(examples_only["status"], "rejected", "the published examples cannot expose this bug")
        self.assertEqual(examples_only["tests"]["failed"], 0)
        report = self.verify(demo_lis.PATIENCE_BUGGY)
        self.assertEqual(report["status"], "rejected")
        self.assertIn("code.oracle_mismatch", {f["code"] for f in report["findings"]})

    def test_counterexample_is_minimal_and_executable(self):
        report = self.verify(demo_lis.PATIENCE_BUGGY)
        first = report["counterexamples"][0]
        self.assertEqual(first["input"], [[0, 0]])
        self.assertEqual((first["expected"], first["observed"]), (1, 2))
        self.assertTrue(first["shrunk"])

    def test_correct_solutions_verify(self):
        for source in (demo_lis.QUADRATIC, demo_lis.PATIENCE_FIXED):
            report = self.verify(source)
            self.assertEqual(report["status"], "verified")
            self.assertEqual(report["reproducibility"]["status"], "reproduced")
            self.assertIn(report["assurance"], ("exhaustive", "tested"))

    def test_verified_requires_enough_cases(self):
        report, _ = self.verifier.verify(self.spec, impl(demo_lis.QUADRATIC), strategies=("examples",))
        self.assertNotEqual(report["status"], "verified")
        self.assertIn("code.insufficient_coverage", {f["code"] for f in report["findings"]})

    def test_crash_timeout_and_nondeterminism_are_rejected(self):
        cases = {
            "crash": ("def lis(a):\n    return 1 // 0\n", "code.crash"),
            "timeout": ("def lis(a):\n    while True:\n        pass\n", "code.timeout"),
            "random": ("import random\ndef lis(a):\n    return random.randint(0, 1) * len(a)\n", None),
            "set-order": ("def lis(a):\n    return len({str(x) for x in a}) and 0\n", None),
        }
        crash = self.verify(cases["crash"][0])
        self.assertEqual(crash["status"], "rejected")
        self.assertIn("code.crash", {f["code"] for f in crash["findings"]})
        self.assertEqual(self.verify(cases["random"][0])["status"], "rejected")

    def test_input_mutation_is_detected(self):
        report = self.verify("def lis(a):\n    a.sort()\n    return len(set(a))\n")
        self.assertEqual(report["status"], "rejected")

    def test_candidate_cannot_report_its_own_pass(self):
        source = "def lis(a):\n    return len(a)\n__swarm_passed__ = True\nPASSED = True\n"
        self.assertEqual(self.verify(source)["status"], "rejected")

    def test_unverified_reference_is_not_an_oracle(self):
        spec = CodeSpec(id="no-oracle", function="lis", inputs=Args(ListOf(Ints(0, 5), 0, 8)), examples=[([[1, 2]], 2)],
                        properties=[Property("bounded", lambda args, out: 0 <= out <= len(args[0]))], max_size=8, min_cases=20,
                        random_cases=40, adversarial_cases=40)
        report, _ = self.verifier.verify(spec, impl(demo_lis.PATIENCE_BUGGY), references=[impl(demo_lis.QUADRATIC, "ref")])
        self.assertNotEqual(report["status"], "verified")
        self.assertIn("code.unresolved_divergence", {f["code"] for f in report["findings"]})

    def test_verification_is_deterministic(self):
        first = self.verify(demo_lis.PATIENCE_BUGGY)
        second = self.verify(demo_lis.PATIENCE_BUGGY)
        self.assertEqual(first["sha256"], second["sha256"])

    def test_sorted_generator_shrinks_stay_sorted(self):
        gen = Sorted(Ints(0, 9), 0, 6)
        for candidate in gen.shrink([1, 2, 3, 9]):
            self.assertEqual(candidate, sorted(candidate))


class WorkflowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.results = demo_lis.run_demo()

    def test_revision_loop_catches_then_verifies(self):
        run = self.results["lis-alpha-revised"]
        self.assertEqual(run["summary"]["status"], "verified")
        self.assertEqual(run["summary"]["revision_rounds"], 1)
        self.assertEqual(run["rounds"][0]["report"]["status"], "rejected")
        self.assertEqual(run["rounds"][1]["report"]["status"], "verified")
        self.assertIsNotNone(run["rounds"][0]["feedback_sent"])

    def test_competitor_verified_independently(self):
        self.assertEqual(self.results["lis-gamma-competitor"]["summary"]["status"], "verified")

    def test_model_approval_does_not_rescue_a_rejected_run(self):
        run = self.results["lis-alpha-no-revision"]
        self.assertEqual(run["summary"]["status"], "rejected")
        types = {d["type"] for d in run["summary"]["disagreements"]}
        self.assertIn("model_approves_but_not_verified", types)
        r1 = next(c for c in run["decision"]["criteria"] if c["rule"] == "R1")
        self.assertIn("workflow.revision_budget_exhausted", r1["detail"])
        self.assertNotIn("violatedworkflow", r1["detail"])

    def test_same_model_cannot_challenge_itself(self):
        alpha, _, _ = demo_lis.participants()
        policy = AcceptancePolicy(required_contracts=("code_correctness",))
        workflow = VerificationWorkflow(CodeVerifier(), policy)
        challenger = ModelChallenger(ScriptedClient(alpha.client.identity, [json.dumps({"cases": []})]))
        run = workflow.run(demo_lis.build_task(), alpha, challenger, run_id="self-challenge")
        self.assertEqual(run.decision["status"], "rejected")
        self.assertIn("workflow.independence_violation", json.dumps(run.to_dict()))

    def test_gateway_client_adapts_chat_without_touching_the_gateway(self):
        class Gateway:
            def __init__(self):
                self.calls = []

            def chat(self, worker, body, audit):
                self.calls.append((worker, body))
                audit({"provider": worker["provider"]})
                return {"choices": [{"message": {"content": "{\"files\": {}}"}}]}

        gateway, audited = Gateway(), []
        client = GatewayClient(gateway, {"provider": "p", "model": "m"}, audited.append)
        self.assertEqual(client.complete("system", "prompt"), "{\"files\": {}}")
        self.assertEqual(client.identity, {"provider": "p", "model": "m"})
        self.assertEqual(gateway.calls[0][1]["messages"][0]["role"], "system")
        self.assertEqual(audited, [{"provider": "p"}])


class StoreAndReplayTests(unittest.TestCase):
    def test_layout_and_generated_replay_test(self):
        with tempfile.TemporaryDirectory() as directory:
            demo_lis.run_demo(ReportStore(directory))
            base = Path(directory) / "runs" / "lis-alpha-no-revision"
            for name in ("run.json", "replay.json", "test_replay.py", "rounds/0/report.json", "rounds/0/bundle.json"):
                self.assertTrue((base / name).is_file(), name)
            self.assertTrue((Path(directory) / "index.json").is_file())
            self.assertEqual(len(json.loads((Path(directory) / "index.json").read_text())["runs"]), 3)
            env = dict(os.environ, RESEARCH_SWARM_ROOT=str(ROOT))
            bad = subprocess.run([sys.executable, "-m", "unittest", "test_replay"], cwd=base, env=env, capture_output=True, text=True)
            self.assertNotEqual(bad.returncode, 0, "the buggy candidate must fail its own counterexamples")
            good = subprocess.run([sys.executable, "-m", "unittest", "test_replay"], cwd=Path(directory) / "runs" / "lis-alpha-revised",
                                  env=env, capture_output=True, text=True)
            self.assertEqual(good.returncode, 0, good.stderr)

    def test_replay_checks_flag_the_buggy_candidate(self):
        with tempfile.TemporaryDirectory() as directory:
            demo_lis.run_demo(ReportStore(directory))
            replay = json.loads((Path(directory) / "runs" / "lis-alpha-no-revision" / "replay.json").read_text())
            self.assertTrue(any(not check["passed"] for check in replay_checks(replay)))

    def test_store_rejects_path_traversal(self):
        store = ReportStore(tempfile.mkdtemp())
        with self.assertRaises(Exception):
            store.get("../../etc/passwd")


if __name__ == "__main__":
    unittest.main()
