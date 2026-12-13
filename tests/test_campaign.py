import json
import tempfile
import unittest
import urllib.error
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from research_swarm import campaign, colab
from research_swarm.dashboard import Dashboard
from research_swarm.model import SwarmError
from research_swarm.orchestrator import Orchestrator
from research_swarm.runtime import ProcessResult
from research_swarm.store import Store

WITNESS = {"pages": 4, "survivors": 2, "score_cost": 1, "buckets": 3, "bound_cost": 2, "setup": 2}


class FakeGateway:
    def chat(self, worker, request, audit):
        audit({"gateway": worker["gateway"], "provider": worker["provider"], "model": worker["model"],
               "status": "passed", "observed": {"provider": worker["provider"], "model": worker["model"]},
               "quota": {}, "usage": {"total_tokens": 30}})
        return {"choices": [{"message": {"content": json.dumps(WITNESS)}}]}


class CampaignTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        patcher = patch("research_swarm.campaign.supervisors.generate", return_value=ProcessResult(
            0, "Evaluate once; include a counterexample. Representative traces remain necessary."))
        self.native = patcher.start()
        self.addCleanup(patcher.stop)

    def test_blocked_source_then_resume_and_replay(self):
        with closing(Store(self.root)) as store:
            run = campaign.start(store)
            with self.assertRaisesRegex(SwarmError, "included-subscription"):
                Orchestrator(store).resume(run, allow_paid=True)
            with patch("research_swarm.campaign.discovery._fetch", side_effect=urllib.error.URLError("fixture")):
                Orchestrator(store).resume(run, allow_subscription=True)
            self.assertEqual(store.run(run)["status"], "blocked")
            self.assertIsNotNone(campaign.checkpoint(store, run, "topic"))
            self.assertEqual(self.native.call_count, 0)
            cursor = list(store.events(run))[-1]["seq"]

        with closing(Store(self.root)) as store, patch(
            "research_swarm.campaign.discovery._fetch", return_value=b"<title>QUEST: Efficient Long-Context Inference</title>"
        ), patch("research_swarm.campaign.managed.Managed", return_value=FakeGateway()):
            swarm = Orchestrator(store)
            swarm.resume(run, allow_subscription=True)
            status = swarm.status(run)
            self.assertEqual(status["status"], "succeeded")
            self.assertTrue(status["verification"]["worker_witness_valid"])
            self.assertEqual([call.args[0] for call in self.native.call_args_list], ["claude", "codex"])
            worker = next(attempt for attempt in store.attempts(run) if attempt["task"] == "candidate")
            self.assertEqual(worker["identity"]["model"], campaign.WORKER["model"])
            self.assertEqual(store.run_metrics(run)["calls"], 1)
            self.assertEqual(len([attempt for attempt in store.attempts(run) if attempt["task"] == "topic"]), 1)
            self.assertEqual([attempt["status"] for attempt in store.attempts(run)
                              if attempt["task"] == "literature"], ["blocked", "passed"])
            self.assertTrue(swarm.replay(run)["passed"])
            self.assertTrue(all(event["seq"] > cursor for event in store.events(run, after=cursor)))
            artifact = Dashboard.artifact(store, store.run(run), "research-findings.md")
            self.assertIn("was falsified", artifact["content"])
            self.assertEqual(campaign.bytes_hash(artifact["content"]), artifact["sha256"])

    def test_interrupted_attempt_retries_after_restart(self):
        from research_swarm.runtime import workspace

        with closing(Store(self.root)) as store:
            run = campaign.start(store)
            with store.lock(run) as root:
                store.set_status(run, "running")
                path = workspace(root / "workspaces", "topic", {})
                store.start_attempt(run, "topic", 1, {"id": "operator"}, path)

        with closing(Store(self.root)) as store:
            swarm = Orchestrator(store)
            self.assertEqual(swarm.status(run)["status"], "interrupted")
            self.assertEqual(swarm.status(run)["tasks"][0]["status"], "interrupted")
            with patch("research_swarm.campaign.discovery._fetch", side_effect=OSError("offline")):
                swarm.resume(run, allow_subscription=True)
            self.assertEqual([attempt["status"] for attempt in store.attempts(run)
                              if attempt["task"] == "topic"], ["interrupted", "passed"])

    def test_independent_verifier_rejects_wrong_witness_and_tampered_metrics(self):
        altered = {**WITNESS, "pages": 16}
        verified = campaign.verify(altered, campaign.grid())
        self.assertFalse(verified["worker_witness_valid"])
        self.assertEqual(verified["claim"], "falsified")
        metrics = campaign.grid()
        metrics["slower"] -= 1
        with self.assertRaisesRegex(SwarmError, "grid check disagreement"):
            campaign.verify(WITNESS, metrics)


class ColabTest(unittest.TestCase):
    class Assignment:
        endpoint = "only-our-test-assignment"
        runtime_proxy_info = SimpleNamespace(url="opaque", token="synthetic-token")

    class Runtime:
        def __init__(self, *_):
            self.stopped = False

        def execute_code(self, code, *, allow_stdin, timeout):
            assert not allow_stdin and "torch.arange" in code
            yield {"content": {"text": 'SWARM_GPU {"gpu":"Tesla T4","memory_mib":15360,"driver":"test",'
                   '"torch":"test","python":"test","result":140}'}}

        def stop(self):
            self.stopped = True

    class Client:
        def __init__(self):
            self.active = 0
            self.paid = 0
            self.assigned = 0
            self.released = []
            self.error = None

        def get_consumption_user_info(self):
            return SimpleNamespace(paid_compute_units_balance=self.paid, consumption_rate_hourly=0,
                                   assignments_count=self.active)

        def _get_assignment(self, _nonce, **_):
            return ColabTest.Assignment() if self.active else object()

        def assign(self, _nonce, **_):
            self.assigned += 1
            self.active = 1
            if self.error:
                raise self.error
            return ColabTest.Assignment()

        def unassign(self, endpoint):
            self.released.append(endpoint)
            self.active = 0

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.journal = Path(directory.name) / "notebook"
        self.types = (SimpleNamespace(T4=None), SimpleNamespace(STANDARD=None), SimpleNamespace(GPU=None),
                      self.Assignment, self.Runtime)
        self.client = self.Client()
        self.events = []

    def run_controller(self):
        return colab.use_client(self.client, self.types, self.journal, lambda status, *_args, **_kwargs:
                                self.events.append(status))

    def test_free_gpu_events_cleanup_and_receipt(self):
        receipt = self.run_controller()
        self.assertEqual(self.events, ["preflight", "allocating", "allocated", "running", "output", "releasing", "released"])
        self.assertEqual(receipt["gpu"]["result"], 140)
        self.assertEqual(self.client.released, [self.Assignment.endpoint])
        self.assertFalse(self.journal.exists())

    def test_paid_balance_stops_before_allocation(self):
        self.client.paid = 1
        with self.assertRaisesRegex(SwarmError, "preflight"):
            self.run_controller()
        self.assertEqual(self.client.assigned, 0)

    def test_uncertain_allocation_reconciles_the_same_notebook(self):
        self.client.error = TimeoutError("synthetic")
        with self.assertRaises(TimeoutError):
            self.run_controller()
        self.assertTrue(self.journal.is_file())
        self.assertEqual(self.client.assigned, 1)
        self.assertIn("cleanup_pending", self.events)
        self.client.error = None
        self.assertEqual(self.run_controller()["cleanup"], "released")
        self.assertEqual(self.client.released, [self.Assignment.endpoint, self.Assignment.endpoint])


if __name__ == "__main__":
    unittest.main()
