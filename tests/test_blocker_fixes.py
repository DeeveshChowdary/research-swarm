"""Persistence and authorization regressions for the local dashboard."""

import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from research_swarm import demo, discovery, managed, remote_trial
from research_swarm.agents import Agents
from research_swarm.config import require_supervisor_authorization
from research_swarm.dashboard import Dashboard
from research_swarm.gateways import AIHorde, gateway_token, set_gateway_token
from research_swarm.model import SwarmError, canonical
from research_swarm.orchestrator import Orchestrator
from research_swarm.pool import ModelPool
from research_swarm.runtime import ProcessResult
from research_swarm.store import Store
from research_swarm.supervisors import failure_reason


class MemoryKeychain:
    def __init__(self):
        self.items = {}

    def get(self, name):
        return self.items.get(name)

    def put(self, name, value):
        if value is None:
            self.items.pop(name, None)
        else:
            self.items[name] = value


class PersistenceTests(unittest.TestCase):
    def test_restart_retains_managed_key_and_account_without_serializing_secret(self):
        backend = MemoryKeychain()
        token = "synthetic-provider-key"
        account = "a" * 32
        setup = managed.settings("cloudflare-ai", account)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            with closing(Dashboard(root, secrets=backend)) as service, closing(Store(root)) as store:
                with patch.object(service, "_queue_scan"):
                    view = service.save_provider_key(store, {"provider": "cloudflare-ai", "credential": token,
                                                               "account": account, "confirm_free": True})
                self.assertIn("cloudflare-ai", view["connected_keys"])
                self.assertNotIn(token, canonical(view))
            with closing(Dashboard(root, secrets=backend)) as service, closing(Store(root)) as store:
                self.assertEqual(gateway_token(setup), token)
                self.assertIn("cloudflare-ai", service.onboarding(store)["connected_keys"])
                service.save_provider_key(store, {"provider": "cloudflare-ai", "credential": ""})
                self.assertIsNone(backend.get("cloudflare-ai"))
            self.assertTrue(all(token.encode() not in path.read_bytes() for path in root.glob("*") if path.is_file()))

    def test_migrates_keys_still_available_inside_the_current_process(self):
        setup = managed.settings("cohere")
        set_gateway_token(setup, "synthetic-previous-connection")
        backend = MemoryKeychain()
        with tempfile.TemporaryDirectory() as directory, closing(Dashboard(Path(directory), secrets=backend)) as service:
            self.assertIn("cohere", service.managed)
            self.assertEqual(backend.get("cohere")["token"], "synthetic-previous-connection")

    def test_subscription_policy_refuses_api_keys_and_requires_opt_in(self):
        sessions = {"claude": {"auth": "session"}, "codex": {"auth": "session"}}
        with self.assertRaisesRegex(SwarmError, "explicit"):
            require_supervisor_authorization(sessions)
        require_supervisor_authorization(sessions, allow_subscription=True)
        with self.assertRaisesRegex(SwarmError, "first-party"):
            require_supervisor_authorization({"claude": {"auth": "api_key"}}, allow_subscription=True)

    def test_subscription_run_cannot_resume_with_paid_policy(self):
        sessions = {label: {"auth": "session", "model": "test-model"} for label in ("claude", "codex")}
        with tempfile.TemporaryDirectory() as directory, closing(Store(Path(directory))) as store:
            swarm = Orchestrator(store)
            with patch.object(swarm.docker, "image_id", return_value="test-verifier"):
                run = swarm.start(demo.SPEC, {"supervisors": sessions, "verifier_image": "test-verifier"},
                                  fixture=True, allow_subscription=True)
            self.assertEqual(store.run(run)["config"]["supervisor_usage"], "included_subscription")
            with self.assertRaisesRegex(SwarmError, "included subscription policy"):
                swarm.resume(run, allow_paid=True)

    def test_bounded_supervisor_trial_uses_the_existing_public_verifier(self):
        worker = remote_trial.horde_workers({"example/model": {"owned_by": "aihorde"}})[0]
        spec = remote_trial.spec([worker], supervisor_trial=True)
        config = {"workers": [worker], "gateways": {"aihorde": remote_trial.GATEWAY},
                  "supervisors": {label: {"auth": "session", "model": "test-model"}
                                  for label in ("claude", "codex")}}
        with tempfile.TemporaryDirectory() as directory, closing(Store(Path(directory))) as store:
            swarm = Orchestrator(store)
            rid = swarm.start(spec, config, fixture=True, allow_subscription=True)
            record = store.run(rid)
            self.assertTrue(record["config"]["supervisor_trial"])
            self.assertIsNone(record["config"]["verifier_image"])
            self.assertEqual(record["config"]["supervisor_usage"], "included_subscription")
            with self.assertRaisesRegex(SwarmError, "verifier_image"):
                swarm.start({**spec, "objective": "different task"}, config, fixture=True, allow_subscription=True)
        plan = remote_trial.plan(spec)
        with self.assertRaisesRegex(SwarmError, "one attempt"):
            remote_trial.check_supervisor_plan(plan, spec)
        plan["tasks"][0]["max_attempts"] = 1
        self.assertEqual(remote_trial.check_supervisor_plan(plan, spec), plan)

    def test_cli_errors_use_known_categories_without_account_details(self):
        result = ProcessResult(1, "", "The model is not supported. Account detail: synthetic-secret")
        self.assertEqual(failure_reason(result), "model unavailable for this login")

    def test_supervisor_trial_revises_a_wrong_result_on_the_other_pinned_route(self):
        self._exercise_supervisor_revision(False)

    def test_supervisor_trial_recovers_a_verified_candidate_after_a_failed_revision(self):
        self._exercise_supervisor_revision(True)

    def _exercise_supervisor_revision(self, regression):
        catalog = [{"id": name, "owned_by": "aihorde"} for name in ("example/a", "example/b")]
        workers = remote_trial.horde_workers({row["id"]: row for row in catalog})
        spec = remote_trial.spec(workers, supervisor_trial=True)
        config = {"workers": workers, "gateways": {"aihorde": remote_trial.GATEWAY},
                  "supervisors": {label: {"auth": "session", "model": "test-model"}
                                  for label in ("claude", "codex")}}
        ready = {worker["id"]: {"context_limit": None} for worker in workers}
        reviews = []

        def plan(_agent, _label, brief):
            proposed = remote_trial.plan(brief)
            proposed["tasks"][0]["max_attempts"] = 1
            return proposed

        def review(_agent, label, stage, _brief, value):
            if stage == "plan":
                return {"approve": True, "reason": "Conforms to the fixed plan"}
            decision = value["verification"]["passed"] and (
                not regression or label == "claude" or "assessment" in value)
            reviews.append((label, decision))
            result = {"approve": decision, "reason": "Independent result review"}
            if not decision and value["verification"]["passed"]:
                result["revisions"] = {"answer-1": "Review the expected artifact format"}
            return result

        def gateway(_client, path, body, headers, **_):
            self.assertFalse(headers)
            if path == "/models":
                return {"data": catalog}, {}
            if body["model"] == "example/a":
                self.assertEqual(body["messages"][0]["content"], remote_trial.TASK)
                value = "140" if regression else "91"
            else:
                self.assertEqual(body["messages"][0]["content"], remote_trial.SUPERVISOR_REVISION)
                value = "70" if regression else "140"
            return {"model": body["model"], "choices": [{"message": {"content": value}}]}, {}

        with (tempfile.TemporaryDirectory() as directory, closing(Store(Path(directory))) as store,
              patch("research_swarm.orchestrator.require_auth"), patch.object(Agents, "plan", plan),
              patch.object(Agents, "review", review), patch.object(ModelPool, "candidates", return_value=ready),
              patch.object(AIHorde, "_http", gateway)):
            swarm = Orchestrator(store)
            run = swarm.start(spec, config, fixture=True, allow_subscription=True)
            if regression:
                with patch.object(swarm, "_review_earlier_trial_candidate", return_value=False):
                    with self.assertRaisesRegex(SwarmError, "failed after review"):
                        swarm.resume(run, allow_subscription=True)
                rejection = store.checkpoint(run, "scientific-result")
            swarm.resume(run, allow_subscription=True)
            self.assertEqual(store.run(run)["status"], "succeeded")
            if regression:
                self.assertEqual(reviews, [("claude", True), ("codex", False), ("claude", False),
                                           ("codex", False), ("claude", True), ("codex", True)])
                self.assertEqual(store.checkpoint(run, "scientific-result")["phase"], "verify-fallback")
                self.assertEqual(store.checkpoint(run, "before-fallback:scientific-result"), rejection)
                self.assertEqual(rejection["status"], "rejected")
                self.assertEqual(store.run_metrics(run)["calls"], 2)
            else:
                self.assertEqual(reviews, [("claude", False), ("codex", False), ("claude", True), ("codex", True)])
                self.assertEqual(store.checkpoint(run, "scientific-result")["phase"], "verify1")
            switches = [event for event in store.events(run) if event["event"] == "worker_failover"]
            self.assertEqual(switches[0]["to_identity"]["model"], "example/b")
            self.assertEqual(swarm.replay(run), store.checkpoint(run, "verification"))

    def test_public_worker_accepts_only_a_complete_unambiguous_final_answer(self):
        self.assertEqual(remote_trial.parse_answer("<think>First consider 125.</think>\n<final>140</final>"), "140")
        self.assertEqual(remote_trial.parse_answer(r"\boxed{140}"), "140")
        for invalid in ("<think>140", "The worker compared 139 and 140.", "140 or 142"):
            with self.subTest(invalid=invalid), self.assertRaisesRegex(SwarmError, "unambiguous"):
                remote_trial.parse_answer(invalid)

    def test_anonymous_discovery_gate_rejects_custom_manifests_and_untrusted_gateway_calls(self):
        prompt = discovery.PROPOSE + "\nLLM inference efficiency / cache.\n1. Published metadata."
        body = {"messages": [{"role": "user", "content": prompt}], "max_tokens": discovery.PUBLIC_BUDGET}
        client = AIHorde(remote_trial.GATEWAY)
        with self.assertRaisesRegex(SwarmError, "fixed public prompts"):
            client._request("/chat/completions", body)
        with tempfile.TemporaryDirectory() as directory, closing(Store(Path(directory))) as store:
            # Use a syntactically valid worker regardless of catalog changes.
            target = {**remote_trial.horde_workers({"example/model": {"owned_by": "aihorde"}})[0],
                      "capabilities": ["research"]}
            raw = {"workers": [target], "gateways": {"aihorde": remote_trial.GATEWAY}}
            with self.assertRaisesRegex(SwarmError, "fixed public data"):
                Orchestrator(store).start(discovery.spec({}, [["one"], ["two"]]), raw, fixture=True)
