"""Persistence and authorization regressions for the local dashboard."""

import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from research_swarm import demo, discovery, managed, remote_trial
from research_swarm.config import require_supervisor_authorization
from research_swarm.dashboard import Dashboard
from research_swarm.gateways import AIHorde, gateway_token, set_gateway_token
from research_swarm.model import SwarmError, canonical
from research_swarm.orchestrator import Orchestrator
from research_swarm.store import Store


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
