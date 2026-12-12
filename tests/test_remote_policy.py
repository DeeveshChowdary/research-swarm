"""Remote-only policy, shared quota and API-only scientific trial."""

import copy
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from research_swarm import remote_trial
from research_swarm.config import load_config
from research_swarm.dashboard import Dashboard
from research_swarm.gateways import AIHorde, adapter
from research_swarm.model import SwarmError
from research_swarm.orchestrator import Orchestrator
from research_swarm.store import Store


class RemotePolicyTests(unittest.TestCase):
    def config(self):
        return json.loads((Path(__file__).parents[1] / "examples" / "live-providers.json").read_text())

    def test_remote_proxy_is_explicit_and_local_runtime_is_always_blocked(self):
        raw = self.config()
        raw["parallelism"] = 100
        self.assertEqual(load_config(raw, fixture=False, allow_paid=True)["parallelism"], 100)
        for host in ("http://127.0.0.1:11434/v1", "https://ollama.example.org/v1", "http://vllm:8000/v1"):
            invalid = copy.deepcopy(raw)
            invalid["gateways"]["omniroute"]["base_url"] = host
            with self.subTest(host=host), self.assertRaisesRegex(SwarmError, "local model|local runtimes"):
                load_config(invalid, fixture=False, allow_paid=True)
        del raw["gateways"]["omniroute"]["remote_proxy"]
        with self.assertRaisesRegex(SwarmError, "trusted remote API proxy"):
            load_config(raw, fixture=False, allow_paid=True)

    def test_rejects_local_mode_weights_and_model_launch(self):
        for key, invalid in (("inference_mode", "local"), ("model", "something.gguf"),
                             ("sup_model", "ollama run qwen")):
            raw = self.config()
            if key == "inference_mode":
                raw[key] = invalid
            elif key == "model":
                raw["workers"][0].update(model=invalid, route="groq/" + invalid)
            else:
                raw["supervisors"]["claude"]["model"] = invalid
            with self.subTest(key=key), self.assertRaises(SwarmError):
                load_config(raw, fixture=False, allow_paid=True)

    def test_gateway_constructor_rejects_local_inference_before_network(self):
        raw = self.config()["gateways"]["omniroute"]
        raw["base_url"] = "http://127.0.0.1:11434/v1"
        with self.assertRaisesRegex(SwarmError, "local model server"):
            adapter(raw)

    def test_provider_slot_and_provider_quota_are_shared_across_models(self):
        with tempfile.TemporaryDirectory() as directory:
            a, b = Store(Path(directory)), Store(Path(directory))
            self.addCleanup(a.close)
            self.addCleanup(b.close)
            first = {"provider": "groq", "model": "one", "provider_rpm": 2, "provider_concurrency": 1}
            second = {**first, "model": "two"}
            running, _ = a.reserve_model(first, 2)
            self.assertIsNone(b.reserve_model(second, 1))
            a.finish_model(running, 1)
            self.assertIsNone(b.reserve_model(second, 2, minimum=2))
            reserved = b.reserve_model(second, 2)
            self.assertEqual(reserved[1], 1)
            b.finish_model(reserved[0], 1)
            self.assertIsNone(a.reserve_model(first, 1))

    def test_custom_hosted_objectives_do_not_require_native_supervisors(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            raw = self.config()
            dashboard = Dashboard(root, raw)
            self.addCleanup(dashboard.close)
            store = Store(root)
            self.addCleanup(store.close)
            with (
                patch("research_swarm.dashboard.ModelPool.candidates", return_value={}),
                self.assertRaisesRegex(SwarmError, "each objective capability"),
            ):
                dashboard.submit(store, {"objective": "Compare two algorithms", "mode": "hosted"})
            with (
                patch("research_swarm.dashboard.ModelPool.candidates",
                      return_value={raw["workers"][0]["id"]: raw["workers"][0]}),
                patch.object(Orchestrator, "start", return_value="run") as start,
                patch.object(dashboard, "_queue") as queue,
            ):
                self.assertEqual(dashboard.submit(
                    store, {"objective": "Compare two algorithms", "mode": "hosted", "workers": 25},
                ), {"id": "run"})
                _, config = start.call_args.args
                self.assertEqual(config["supervisors"], {})
                self.assertEqual(config["parallelism"], 25)
                self.assertFalse(start.call_args.kwargs["allow_paid"])
                self.assertFalse(queue.call_args.kwargs["cost"])


class RemoteTrialTests(unittest.TestCase):
    def test_public_trial_never_sends_workspaces_and_replays_without_calling_api(self):
        calls = []
        models = remote_trial.PREFERRED[:3]

        def server(client, resource, body, headers, **kwargs):
            self.assertEqual(headers, {})
            if resource == "/models":
                return {"data": [{"id": model, "owned_by": "aihorde"} for model in models]}, {}
            (message,) = body["messages"]
            calls.append((body["model"], message["content"]))
            if message["content"] == remote_trial.BENCHMARK:
                reply = "42"
            elif message["content"] == remote_trial.REVISION:
                reply = "1 + 4 + 9 + 16 + 25 + 36 + 49 = 140"
            else:
                self.assertEqual(message["content"], remote_trial.TASK)
                reply = "100" if body["model"] == models[0] else "140"
            return {"model": body["model"], "choices": [{"message": {"content": reply}}],
                    "usage": {"total_tokens": 30}}, {}

        with tempfile.TemporaryDirectory() as directory, patch.object(AIHorde, "_http", server):
            store = Store(Path(directory))
            self.addCleanup(store.close)
            spec, config = remote_trial.prepare(store, 100)
            swarm = Orchestrator(store)
            run = swarm.start(spec, config, fixture=True)
            swarm.resume(run)
            report = swarm.status(run)["scientific_verification"]
            self.assertEqual(report["phase"], "verify1")
            self.assertEqual(report["tests_passed"], 3)
            self.assertEqual(store.run_metrics(run)["retries"], 1)
            self.assertEqual(store.run_metrics(run)["calls"], 4)
            self.assertEqual({model for model, _ in calls}, set(models))
            before = len(calls)
            swarm.replay(run)
            self.assertEqual(len(calls), before)
            client = adapter(remote_trial.GATEWAY)
            with self.assertRaisesRegex(SwarmError, "fixed public"):
                client.chat(config["workers"][0], {"messages": [{"role": "user", "content": "private content"}]}, list().append)
            self.assertEqual(len(calls), before)
