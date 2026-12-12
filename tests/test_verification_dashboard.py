import json
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import urlopen

from research_swarm.dashboard import Dashboard, make_server
from research_swarm.verification import ReportStore, demo_lis
from research_swarm.verification.api import aggregate, handle
from research_swarm.verification.workflow import evaluate_artifact

ROOT = Path(__file__).parents[1]


def seed(state: Path) -> None:
    store = ReportStore(state / "verification")
    demo_lis.run_demo(store)
    artifact = {"kind": "statistical_claim", "id": "summary-only", "claim": {"type": "difference"},
                "reported": {"mean_a": 10, "mean_b": 11, "sd_a": 1, "sd_b": 1, "n_a": 40, "n_b": 40, "p_value": 0.5}}
    record = evaluate_artifact(artifact, title="summary only")
    record["group"] = "test"
    store.save_evaluation(record, {"artifact": artifact})


class VerificationApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.directory = tempfile.TemporaryDirectory()
        cls.state = Path(cls.directory.name)
        seed(cls.state)

    @classmethod
    def tearDownClass(cls):
        cls.directory.cleanup()

    def test_index_reports_status_tests_counterexamples_and_disagreements(self):
        data = handle(self.state, "/api/verification")
        statuses = {run["id"]: run["summary"]["status"] for run in data["runs"]}
        self.assertEqual(statuses["lis-alpha-revised"], "verified")
        self.assertEqual(statuses["lis-alpha-no-revision"], "rejected")
        self.assertIn("summary-only", statuses)
        self.assertNotEqual(statuses["summary-only"], "verified")
        total = data["aggregate"]
        self.assertGreater(total["tests_failed"], 0)
        self.assertGreater(total["counterexamples"], 0)
        self.assertGreaterEqual(total["disagreements"], 1)
        self.assertEqual(total["runs"], len(data["runs"]))

    def test_run_detail_and_replay_material(self):
        record = handle(self.state, "/api/verification/runs/lis-alpha-no-revision")
        self.assertEqual(record["decision"]["status"], "rejected")
        replay = handle(self.state, "/api/verification/runs/lis-alpha-no-revision/replay")
        self.assertTrue(replay["cases"])
        artifact = handle(self.state, "/api/verification/runs/summary-only/artifact")
        self.assertEqual(artifact["kind"], "statistical_claim")

    def test_unknown_and_malicious_ids_are_refused(self):
        for path in ("/api/verification/runs/nope", "/api/verification/runs/..%2f..%2fetc", "/api/verification/other"):
            with self.assertRaises(Exception):
                handle(self.state, path)

    def test_aggregate_of_nothing(self):
        self.assertEqual(aggregate([])["runs"], 0)


class VerificationServerTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        seed(Path(directory.name))
        self.service = Dashboard(Path(directory.name), demo_delay=0)
        self.addCleanup(self.service.close)
        try:
            self.server = make_server(self.service, 0)
        except PermissionError:
            self.skipTest("Loopback server is blocked by the execution environment")
        self.addCleanup(self.server.server_close)
        thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(self.server.shutdown)
        self.address = f"http://127.0.0.1:{self.server.server_port}"

    def test_endpoints_and_static_page(self):
        with urlopen(self.address + "/api/verification") as response:
            body = json.loads(response.read())
        self.assertEqual(body["aggregate"]["status"]["verified"], 2)
        with urlopen(self.address + "/api/verification/runs/lis-alpha-revised") as response:
            self.assertEqual(json.loads(response.read())["decision"]["status"], "verified")
        with self.assertRaises(HTTPError) as caught:
            urlopen(self.address + "/api/verification/runs/missing")
        caught.exception.close()
        self.assertEqual(caught.exception.code, 404)
        with urlopen(self.address + "/verification.js") as response:
            self.assertIn("verification-view", response.read().decode())
        with urlopen(self.address + "/") as response:
            html = response.read().decode()
        self.assertIn("/verification.js", html)
        self.assertIn('id="verification-view"', html)

    def test_script_never_uses_inner_html(self):
        source = (ROOT / "research_swarm" / "web" / "verification.js").read_text()
        self.assertNotIn("innerHTML", source)


class VerifyCliTests(unittest.TestCase):
    def run_cli(self, *args):
        return subprocess.run([sys.executable, "-m", "research_swarm", *args], cwd=ROOT, capture_output=True, text=True)

    def test_demo_artifact_replay_and_list(self):
        with tempfile.TemporaryDirectory() as directory:
            demo = self.run_cli("--state-dir", directory, "verify", "demo")
            self.assertEqual(demo.returncode, 0, demo.stderr)
            self.assertIn("lis-alpha-no-revision", demo.stdout)
            artifact = Path(directory) / "claim.json"
            artifact.write_text(json.dumps({"kind": "identity", "id": "bad-binomial", "lhs": "(x+y)^2", "rhs": "x^2+y^2"}))
            checked = self.run_cli("--state-dir", directory, "verify", "artifact", str(artifact))
            self.assertEqual(checked.returncode, 2)
            self.assertEqual(json.loads(checked.stdout)["status"], "rejected")
            replay = self.run_cli("--state-dir", directory, "verify", "replay", "lis-alpha-no-revision")
            self.assertEqual(replay.returncode, 1)
            fixed = self.run_cli("--state-dir", directory, "verify", "replay", "lis-alpha-revised")
            self.assertEqual(fixed.returncode, 0, fixed.stdout)
            listing = json.loads(self.run_cli("--state-dir", directory, "verify", "list").stdout)
            self.assertEqual(len(listing["runs"]), 4)


if __name__ == "__main__":
    unittest.main()
