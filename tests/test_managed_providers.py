"""Hosted provider authorization, free-only selection and admission."""

import json
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from research_swarm import managed, objectives, provider_pool
from research_swarm.dashboard import Dashboard
from research_swarm.gateways import set_gateway_token
from research_swarm.model import SwarmError
from research_swarm.orchestrator import Orchestrator
from research_swarm.store import Store


class ManagedProviderTests(unittest.TestCase):
    def test_anonymous_adapter_uses_no_authorization_and_rejects_changes_of_model(self):
        client = managed.Managed(managed.settings("pollinations"))
        worker = managed.worker_for("pollinations", "openai-fast")
        observed = []

        def response(_, resource, body, headers, **kwargs):
            self.assertEqual(headers, {})
            if resource == "/models":
                return [{"name": "openai-fast", "tier": "anonymous"}], {}
            self.assertEqual(body["model"], "openai-fast")
            return {"model": "substituted", "choices": [{}]}, {}

        with patch.object(managed.Managed, "_http", response):
            with self.assertRaisesRegex(SwarmError, "pinned provider/model"):
                client.chat(worker, {"messages": []}, observed.append)
        self.assertEqual(observed[0]["status"], "failed")

    def test_free_catalog_rejects_routes_with_paid_values_and_automatic_models(self):
        zero = {"pricing": {"prompt": "0", "completion": "0"}}
        for service in ("kilo-gateway", "openrouter", "routeway"):
            self.assertTrue(managed.allowed(service, "vendor/model:free", zero))
            self.assertFalse(managed.allowed(service, "vendor/model", zero))
            self.assertFalse(managed.allowed(service, "vendor/model:free", {"pricing": {"prompt": "0", "completion": "1"}}))
        self.assertFalse(managed.allowed("kilo-gateway", "kilo-auto/free", zero))

    def test_key_entry_discovers_benchmarks_and_schedules_eligible_model(self):
        key = "synthetic-private-token"
        model = "llama-3.1-8b-instant"
        objective = "Compare fixed test strategies."
        requested = []

        def response(client, resource, body, headers, **kwargs):
            self.assertEqual(headers["Authorization"], "Bearer " + key)
            if resource == "/models":
                return {"data": [{"id": model}, {"id": "paid-variant"}]}, {}
            requested.append(body["model"])
            prompt = body["messages"][-1]["content"]
            if prompt == managed.BENCHMARK_PROMPT:
                output = "# Research\n\n42"
            else:
                assignment = json.loads(prompt)["assignment"]
                output = objectives.mock_outputs(objective)[assignment["outputs"][0]]
            return {"model": model, "choices": [{"message": {"content": output}}]}, {}

        with tempfile.TemporaryDirectory() as directory, patch.object(managed.Managed, "_http", response):
            root = Path(directory)
            dashboard = Dashboard(root)
            self.addCleanup(dashboard.close)
            with closing(Store(root)) as store:
                with self.assertRaisesRegex(SwarmError, "without paid usage"):
                    dashboard.save_provider_key(store, {"provider": "groq", "credential": key})
                dashboard.save_provider_key(store, {"provider": "groq", "credential": key, "confirm_free": True})
                dashboard.onboarding_pool.shutdown()
                view = dashboard.onboarding(store)
                self.assertNotIn(key, json.dumps(view))
                self.assertTrue(view["managed"]["providers"]["groq"]["connected"])
                self.assertEqual(view["managed"]["capacity"]["available_worker_slots"], 1)
                self.assertEqual(requested, [model])
                config = dashboard._hosted_configuration(store)
                swarm = Orchestrator(store)
                run = swarm.start(objectives.spec(objective), config, fixture=True)
                swarm.resume(run)
                self.assertEqual(swarm.status(run)["status"], "succeeded")
                self.assertEqual(requested, [model] * 4)
                self.assertTrue(swarm.replay(run)["passed"])
                set_gateway_token(managed.settings("groq"), None)
                self.assertEqual(dashboard.onboarding(store)["managed"]["providers"]["groq"]["ready"], 0)

    def test_capacity_deduplicates_same_provider_but_preserves_independent_quotas(self):
        model = "nvidia/nemotron:free"
        workers = [managed.worker_for("kilo-gateway", model), managed.worker_for("openrouter", model)]
        workers.append({**workers[0], "gateway": "omniroute"})
        with tempfile.TemporaryDirectory() as directory, closing(Store(Path(directory))) as store:
            actual = provider_pool.capacity(store, workers)
            self.assertEqual(actual["distinct_models"], 1)
            self.assertEqual(actual["providers"], {"kilo-gateway": 1, "openrouter": 1})
