import copy
import json
import tempfile
import threading
import time
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import Mock, patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from research_swarm import demo
from research_swarm.dashboard import APIError, Dashboard, make_server
from research_swarm.model import SwarmError
from research_swarm.orchestrator import Orchestrator
from research_swarm.store import Store


EXAMPLE_CONFIG = json.loads((Path(__file__).parents[1] / "examples" / "providers.json").read_text())
OBJECTIVE = "Compare local indexing with a streaming scan.\nInclude assumptions and reproducibility."
FIXTURE_KEYS = {
    "SWARM_CLAUDE_API_KEY": "fake-claude", "SWARM_CODEX_API_KEY": "fake-codex",
    "SWARM_OMNIROUTE_API_KEY": "fake-gateway",
}


class DashboardServiceTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.service = Dashboard(self.root, copy.deepcopy(EXAMPLE_CONFIG), demo_delay=0.03)
        self.addCleanup(self.service.close)

    def wait_for(self, run, predicate):
        end = time.monotonic() + 8
        while time.monotonic() < end:
            with closing(Store(self.root)) as store:
                details = self.service.detail(store, store.run(run), 0)
            if predicate(details):
                return details
            time.sleep(0.03)
        self.fail(f"Operation did not finish in time: {details}")

    def test_text_demo_uses_real_scheduler_and_replays(self):
        with closing(Store(self.root)) as store:
            run = self.service.submit(store, {"mode": "demo", "objective": OBJECTIVE})["id"]
        data = self.wait_for(run, lambda item: item["status"] in {"succeeded", "failed"})
        self.assertEqual(data["status"], "succeeded")
        self.assertEqual(data["objective"], OBJECTIVE)
        self.assertEqual(data["mode"], "demo")
        self.assertEqual({agent["kind"] for agent in data["agents"]}, {"mock"})
        summary = next(task for task in data["tasks"] if task["id"] == "summary")
        self.assertEqual(summary["depends_on"], ["research", "evaluation"])
        research = next(task for task in data["tasks"] if task["id"] == "research")
        self.assertEqual([attempt["status"] for attempt in research["attempts"]], ["unavailable", "passed"])
        with closing(Store(self.root)) as store:
            artifact = self.service.artifact(store, store.run(run), "summary.md")
            self.assertIn(OBJECTIVE, artifact["content"])
            self.assertIn("Mock agents", artifact["content"])
            cursor = data["cursor"]
            self.service.action(store, store.run(run), "replay", {})
        receipt = self.wait_for(run, lambda item: item["last_replay"] and not item["operation"])
        self.assertTrue(receipt["last_replay"]["passed"])
        self.assertEqual(receipt["last_replay"]["sha256"], data["verification"]["result_sha256"])
        with closing(Store(self.root)) as store:
            delta = self.service.detail(store, store.run(run), cursor)
            self.assertTrue(all(event["seq"] > cursor for event in delta["events"]))

    def test_existing_cli_runs_remain_visible_and_tampering_is_detected(self):
        with closing(Store(self.root)) as store:
            swarm = Orchestrator(store)
            run = swarm.start(demo.SPEC, {}, fixture=True)
            swarm.resume(run)
            detail = self.service.detail(store, store.run(run), 0)
            self.assertEqual(detail["mode"], "demo")
            self.assertEqual(detail["status"], "succeeded")
            self.assertEqual(detail["verification"]["checks"][2]["stdout"], "780\n")
            (self.root / run / "published" / "artifacts" / "moments.py").write_text("modified")
            with self.assertRaisesRegex(APIError, "verified hash"):
                self.service.artifact(store, store.run(run), "moments.py")

    def test_orphaned_running_run_can_be_resumed(self):
        with closing(Store(self.root)) as store:
            run = Orchestrator(store).start(demo.SPEC, {}, fixture=True)
            store.set_status(run, "running")
            self.assertEqual(self.service.summary(store, store.run(run))["status"], "interrupted")
            self.service.action(store, store.run(run), "resume", {})
        self.assertEqual(self.wait_for(run, lambda item: item["status"] == "succeeded")["mode"], "demo")

    def test_live_submission_defaults_to_cost_denial(self):
        with closing(Store(self.root)) as store, patch.dict("os.environ", FIXTURE_KEYS), patch(
            "research_swarm.orchestrator.Docker.image_id",
        ) as docker:
            pool = self.service.model_pool(store)
            self.assertTrue(pool["live_configured"])
            self.assertFalse(pool["live_ready"])
            for token in FIXTURE_KEYS.values():
                self.assertNotIn(token, json.dumps(pool))
            with self.assertRaisesRegex(SwarmError, "cost approval"):
                self.service.submit(store, {"mode": "live", "objective": OBJECTIVE, "approve_cost": True})
            self.service.allow_paid = True
            with self.assertRaisesRegex(SwarmError, "cost approval"):
                self.service.submit(store, {"mode": "live", "objective": OBJECTIVE})
            docker.assert_not_called()
            self.assertFalse(store.history())

    def test_pool_changes_persist_without_altering_provider_config(self):
        initial = copy.deepcopy(self.service.config)
        workers = copy.deepcopy(initial["workers"])
        workers[0]["priority"] = 27
        workers[1]["enabled"] = False
        with closing(Store(self.root)) as store:
            saved = self.service.save_workers(store, {"workers": workers})
            self.assertEqual(saved["workers"][0]["priority"], 27)
            self.assertFalse(saved["workers"][1]["enabled"])
            self.assertEqual(self.service.config, initial)
        with closing(Store(self.root)) as store:
            self.assertEqual(self.service.model_pool(store)["workers"], saved["workers"])
            workers[1]["route"] = "unapproved-paid-model"
            with self.assertRaisesRegex(SwarmError, "authorized free route"):
                self.service.save_workers(store, {"workers": workers})
            self.assertEqual(self.service.model_pool(store)["workers"], saved["workers"])

    def test_catalog_queries_the_operator_endpoint_and_filters_unapproved_ids(self):
        response = Mock()
        response.read.return_value = json.dumps({"data": [{"id": "swarm-python-free"}, {"id": "unapproved-paid"}]}).encode()
        opener = Mock()
        opener.open.return_value.__enter__ = Mock(return_value=response)
        opener.open.return_value.__exit__ = Mock(return_value=None)
        with closing(Store(self.root)) as store, patch.dict("os.environ", FIXTURE_KEYS), patch(
            "research_swarm.dashboard.urllib.request.build_opener", return_value=opener,
        ):
            result = self.service.catalog(store)
        self.assertEqual(result, {"available": ["swarm-python-free"]})
        request = opener.open.call_args.args[0]
        self.assertEqual(request.full_url, "http://omniroute:20128/v1/models")
        self.assertEqual(request.get_header("Authorization"), "Bearer fake-gateway")


class DashboardHTTPTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.service = Dashboard(Path(directory.name), demo_delay=0)
        self.addCleanup(self.service.close)
        try:
            self.server = make_server(self.service, 0)
        except PermissionError:
            self.skipTest("Loopback server is blocked by the execution environment")
        self.addCleanup(self.server.server_close)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.thread.join)
        self.addCleanup(self.server.shutdown)
        self.address = f"http://127.0.0.1:{self.server.server_port}"

    def request(self, path, *, body=None, headers=None):
        options = dict(headers or {})
        if body is not None:
            options.setdefault("Content-Type", "application/json")
        data = json.dumps(body).encode() if body is not None else None
        return urlopen(Request(self.address + path, headers=options, data=data), timeout=5)

    def test_static_api_and_exports(self):
        with self.request("/") as response:
            self.assertIn(b"New research run", response.read())
            self.assertIn("frame-ancestors 'none'", response.headers["Content-Security-Policy"])
        with self.request("/api/runs", body={"objective": OBJECTIVE, "mode": "demo"}) as response:
            self.assertEqual(response.status, 202)
            run = json.load(response)["id"]
        end = time.monotonic() + 6
        while time.monotonic() < end:
            with self.request(f"/api/runs/{run}") as response:
                detail = json.load(response)
            if detail["status"] == "succeeded":
                break
            time.sleep(0.05)
        self.assertEqual(detail["status"], "succeeded")
        with self.request(f"/api/runs/{run}/artifact?name=summary.md&download=1") as response:
            self.assertEqual(response.headers["Content-Disposition"], 'attachment; filename="summary.md"')
            self.assertIn(OBJECTIVE.encode(), response.read())

    def test_validates_hosts_origins_content_types_and_artifact_paths(self):
        for path, body, headers, code in (
            ("/", None, {"Host": "external.example"}, 403),
            ("/api/runs", {"mode": "demo", "objective": OBJECTIVE}, {"Origin": "https://external.example"}, 403),
            ("/api/runs", {}, {"Content-Type": "text/plain"}, 415),
            ("/api/runs", {"mode": "live", "objective": OBJECTIVE}, {}, 400),
            ("/api/runs/0000000000000000/artifact?name=../source", None, {}, 404),
        ):
            with self.subTest(path=path, code=code), self.assertRaises(HTTPError) as result:
                self.request(path, body=body, headers=headers)
            self.assertEqual(result.exception.code, code)
            result.exception.close()


if __name__ == "__main__":
    unittest.main()
