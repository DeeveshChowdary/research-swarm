"""Credential-free socket tests for exact routing and the OpenHarness trial."""

import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from research_swarm import experiment
from research_swarm.config import load_config
from research_swarm.gateways import adapter
from research_swarm.model import SwarmError
from research_swarm.orchestrator import Orchestrator
from research_swarm.pool import CODING_TEST, ModelPool
from research_swarm.runtime import ProcessResult
from research_swarm.store import Store
from research_swarm.supervisors import command_for, session_env


SOURCE = """\
from itertools import groupby

def encode(values):
    return [(value, len(list(group))) for value, group in groupby(values)]
"""
CLAMP = """\
def clamp(value, low, high):
    if low > high:
        raise ValueError("invalid bounds")
    return min(max(value, low), high)
"""
BUGGY_SOURCE = SOURCE.replace("    return", "    if 12 in values:\n        return []\n    return")
PROJECT = Path(__file__).resolve().parents[1]


def worker(name, gateway, provider, model, route):
    return {"id": name, "gateway": gateway, "provider": provider, "model": model, "route": route,
            "cost": "free", "capabilities": ["coding"]}


TARGETS = [
    worker("one", "omni", "groq", "trial-one", "groq/trial-one"),
    worker("two", "omni", "groq", "trial-two", "groq/trial-two"),
    worker("three", "omni", "groq", "trial-three", "groq/trial-three"),
    worker("four", "free", "cerebras", "trial-four", "trial-four-group"),
    worker("duplicate-two", "free", "groq", "trial-two", "trial-two-group"),
    worker("paid-advertised", "free", "vendor", "paid-one", "paid-group"),
]


class TrustedTestRunner:
    """Host execution is only used for test-authored code and verifier fixtures."""

    def image_id(self, image):
        return image

    def run(self, image, argv, cwd, timeout, **kwargs):
        if image == "test-worker":
            assert kwargs["env"]["SWARM_GATEWAY_TOKEN"] in {"omni-fixture", "free-fixture"}
            result = subprocess.run(
                [sys.executable, *argv[1:]], cwd=cwd, timeout=30, text=True, capture_output=True,
                input=kwargs["stdin"], env={**kwargs["env"], "PYTHONPATH": str(PROJECT),
                                           "PATH": os.environ["PATH"]},
            )
        elif "-P" in argv:
            from research_swarm.verification.sandbox import HERE, GUARD, RUNNER

            self_files = {file.name: file.read_text() for file in cwd.iterdir()}
            assert self_files.pop(GUARD) == (HERE / "_guard.py").read_text()
            assert self_files.pop(RUNNER) == (HERE / "_case_runner.py").read_text()
            assert all(source in (SOURCE, BUGGY_SOURCE, experiment.ORACLE) for source in self_files.values())
            assert kwargs["network"] == "none"
            result = subprocess.run([sys.executable, *argv[1:]], cwd=cwd, timeout=25, text=True,
                                    capture_output=True, input=kwargs["stdin"], env=kwargs["env"])
        else:
            if argv[1] == "check.py":
                assert (cwd / "solution.py").read_text() == CLAMP
                assert (cwd / "check.py").read_text() == CODING_TEST
            else:
                assert (cwd / argv[2]).read_text() in (SOURCE, BUGGY_SOURCE)
                assert (cwd / argv[1]).read_text() == experiment.CHECK
            result = subprocess.run([sys.executable, *argv[1:]], cwd=cwd, timeout=5, text=True, capture_output=True)
        return ProcessResult(result.returncode, result.stdout, result.stderr)


class GatewayIntegration(unittest.TestCase):
    def setUp(self):
        self.requests = []
        self.mode = "normal"
        self.trial_failed = False
        fixture = self

        class Server(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def reply(self, code, payload, **headers):
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                for key, value in headers.items():
                    self.send_header(key, value)
                self.end_headers()
                self.wfile.write(json.dumps(payload).encode())

            def do_GET(self):
                from_free = self.headers["Authorization"] == "Bearer free-fixture"
                models = []
                for target in TARGETS:
                    if (target["gateway"] == "free") != from_free:
                        continue
                    row = {"id": target["route"], "context_window": 32768, "available": True}
                    if from_free:
                        row["owned_by"] = "cerebras" if fixture.mode == "ungrouped" else "freellmapi"
                    if target["id"] == "paid-advertised":
                        row["pricing"] = {"prompt": "0.01"}
                    models.append(row)
                self.reply(200, {"data": models})

            def do_POST(self):
                request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                fixture.requests.append((self.path, request["model"]))
                target = next(worker for worker in TARGETS if worker["route"] == request["model"])
                if target["gateway"] == "omni":
                    assert self.path == f"/v1/providers/{target['provider']}/chat/completions"
                else:
                    assert self.path == "/v1/chat/completions"
                    assert self.headers["X-FreeLLM-Cache"] == "bypass"
                prompt = request["messages"][0]["content"]
                headers = {"X-RateLimit-Remaining-Requests": "20"}
                if target["gateway"] == "free":
                    headers["X-Routed-Via"] = f"{target['provider']}/{target['model']}"
                    if fixture.mode == "wrong":
                        headers["X-Routed-Via"] = "another-provider/other-model"
                else:
                    headers["X-OmniRoute-Provider"] = target["provider"]
                    headers["X-OmniRoute-Model"] = target["model"] if fixture.mode != "wrong" else "substituted-model"
                if "You try to break another model" in prompt:
                    name, content = None, '{"cases":[{"args":[[12,12]],"rationale":"Test duplicate 12s"}]}'
                elif "Call record_answer" in prompt:
                    name, arguments = "record_answer", {"value": 42}
                elif "Return the JSON object" in prompt:
                    name, content = None, '{"value":42}'
                elif "implement" in prompt.lower() and "clamp(value" in prompt:
                    name, content = None, json.dumps({"source": CLAMP})
                elif any(message["role"] == "tool" for message in request["messages"]):
                    name, content = None, "Wrote the implementation."
                else:
                    if target["id"] == "one" and not fixture.trial_failed:
                        fixture.trial_failed = True
                        self.reply(429, {"error": {"message": "synthetic quota"}}, **{"Retry-After": "90"})
                        return
                    assignment = json.loads(next(message["content"] for message in request["messages"]
                                                 if message["role"] == "user"))["assignment"]
                    defective = target["id"] == "two" and (not assignment.get("revision") or fixture.mode == "no-repair")
                    source = BUGGY_SOURCE if defective else SOURCE
                    name, arguments = "write_file", {"path": assignment["outputs"][0], "content": source}
                if name:
                    message = {"tool_calls": [{"id": "tool-round-1", "type": "function", "function": {
                        "name": name, "arguments": json.dumps(arguments),
                    }}]}
                else:
                    message = {"content": content}
                self.reply(
                    200, {"model": request["model"], "choices": [{"message": message,
                         "finish_reason": "tool_calls" if name else "stop"}]}, **headers,
                )

        try:
            self.server = ThreadingHTTPServer(("127.0.0.1", 0), Server)
        except PermissionError:
            self.skipTest("Loopback server is blocked by this environment")
        self.addCleanup(self.server.server_close)
        thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(self.server.shutdown)
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.store = Store(Path(directory.name))
        self.addCleanup(self.store.close)
        self.runner = TrustedTestRunner()
        address = f"http://127.0.0.1:{self.server.server_port}/v1"
        self.raw = {
            "gateways": {
                name: {"kind": kind, "base_url": address, "key_env": f"SWARM_FIXTURE_{name.upper()}",
                       "image": "test-worker", "network": "fixture", "free_only": True, "strict_pinning": True,
                       "simulation": True}
                for name, kind in (("omni", "omniroute"), ("free", "freellmapi"))
            },
            "workers": TARGETS,
            "cross_gateway_failover": True,
            "verifier_image": "test-verifier",
        }
        environment = patch.dict(os.environ, {"SWARM_FIXTURE_OMNI": "omni-fixture", "SWARM_FIXTURE_FREE": "free-fixture"})
        environment.start()
        self.addCleanup(environment.stop)
        self.config = load_config(self.raw, fixture=True, allow_paid=False)
        self.pool = ModelPool(self.store, self.config, self.runner)

    def test_discovery_deduplicates_and_never_probes_advertised_paid_models(self):
        state = self.pool.discover()
        self.assertEqual(state["policy"]["primary"], "omni")
        self.assertTrue(all(gateway["connected"] for gateway in state["gateways"].values()))
        pair = next(model for model in state["models"] if model["model"] == "trial-two")
        self.assertEqual({row["gateway"] for row in pair["routes"]}, {"omni", "free"})
        self.assertEqual({row["context_limit"] for row in pair["routes"]}, {32768})
        self.assertFalse(self.pool.candidates())
        self.pool.measure({"paid-advertised"})
        self.assertEqual(self.requests, [])

    def test_free_gateway_rejects_ungrouped_and_wrong_provider(self):
        client = adapter(self.config["gateways"]["free"])
        body = {"messages": [{"role": "user", "content": 'Return the JSON object {"value":42}.'}]}
        events = []
        self.mode = "ungrouped"
        with self.assertRaisesRegex(SwarmError, "unified model group"):
            client.chat(TARGETS[3], body, events.append)
        self.assertEqual(self.requests, [])
        self.mode = "wrong"
        with self.assertRaisesRegex(SwarmError, "pinned provider/model"):
            client.chat(TARGETS[3], body, events.append)
        self.assertEqual(events[-1]["observed"]["provider"], "another-provider")
        self.assertEqual(events[-1]["status"], "failed")

    def test_omniroute_uses_dispatch_headers_over_body_echo(self):
        client = adapter(self.config["gateways"]["omni"])
        self.mode = "wrong"
        events = []
        body = {"messages": [{"role": "user", "content": 'Return the JSON object {"value":42}.'}]}
        with self.assertRaisesRegex(SwarmError, "pinned provider/model"):
            client.chat(TARGETS[0], body, events.append)
        self.assertEqual(events[0]["observed"]["reported_model"], "groq/trial-one")
        self.assertEqual(events[0]["observed"]["model"], "substituted-model")

    @unittest.skipUnless(importlib.util.find_spec("openharness"), "Requires pinned OpenHarness")
    def test_trial_delegates_to_three_models_and_records_cross_gateway_failover(self):
        self.pool.measure({"one", "two", "three", "four"})
        eligible = self.pool.candidates()
        self.assertEqual(set(eligible), {"one", "two", "three", "four"})
        primary = {**self.config, "cross_gateway_failover": False}
        self.assertNotIn("four", ModelPool(self.store, primary).candidates())
        trial = experiment.spec([worker for worker in TARGETS if worker["id"] in eligible])
        swarm = Orchestrator(self.store, self.runner)
        run = swarm.start(trial, self.raw, fixture=True)
        try:
            swarm.resume(run)
        except SwarmError as exc:
            from research_swarm.verification import ReportStore

            reports = ReportStore(self.store.root / "verification")
            phase = swarm.status(run)["scientific_verification"]["phase"]
            record = reports.get(f"{run}-{phase}")
            details = [(report["subject"], report["status"], report["findings"][:2]) for report in record["reports"]]
            self.fail(f"{exc}: {record['decision']['reasons']} {details}")
        result = swarm.status(run)
        self.assertEqual(result["status"], "succeeded")
        rows = self.store.attempts(run)
        passed = {row["identity"]["model"] for row in rows if row["status"] == "passed"}
        self.assertEqual(passed, {"trial-two", "trial-three", "trial-four"})
        events = list(self.store.events(run))
        swap = next(event for event in events if event["event"] == "worker_failover")
        self.assertEqual(swap["from_identity"]["gateway"], "omni")
        self.assertEqual(swap["to_identity"]["gateway"], "free")
        first = next(event for event in events if event["event"] == "gateway_call" and event["status"] == "unavailable")
        self.assertEqual(first["quota"]["retry_after"], 90)
        self.assertTrue(all(check["stdout"] == "3280 run-length cases passed\n" for check in result["verification"]["checks"]))
        self.assertEqual(result["scientific_verification"]["status"], "verified")
        self.assertEqual(result["scientific_verification"]["phase"], "verify1")
        initial = self.store.checkpoint(run, "scientific-reports:verify0")
        defect = next(report for report in initial if report["subject"] == "scientific-2")
        self.assertEqual(defect["status"], "rejected")
        self.assertTrue(defect["counterexamples"])
        self.assertTrue(any(event.get("role") == "challenger" for event in events))
        calls = len(self.requests)
        self.assertEqual(swarm.replay(run)["result_sha256"], result["verification"]["result_sha256"])
        self.assertEqual(len(self.requests), calls)

    @unittest.skipUnless(importlib.util.find_spec("openharness"), "Requires pinned OpenHarness")
    def test_scientific_rejection_prevents_publication_even_when_operator_checks_pass(self):
        self.mode = "no-repair"
        self.pool.measure({"one", "two", "three", "four"})
        trial = experiment.spec(TARGETS[:4])
        swarm = Orchestrator(self.store, self.runner)
        run = swarm.start(trial, self.raw, fixture=True)
        with self.assertRaisesRegex(SwarmError, "failed after review"):
            swarm.resume(run)
        state = swarm.status(run)
        self.assertTrue(state["verification"]["passed"])
        self.assertEqual(state["scientific_verification"]["status"], "rejected")
        self.assertFalse((self.store.root / run / "published").exists())


class NativeSessionTests(unittest.TestCase):
    def test_existing_session_commands_remove_injected_provider_credentials_and_tools(self):
        with patch.dict(os.environ, {"OPENAI_API_KEY": "not-a-session", "ANTHROPIC_BASE_URL": "http://invalid"}):
            self.assertNotIn("OPENAI_API_KEY", session_env())
            self.assertNotIn("ANTHROPIC_BASE_URL", session_env())
        claude = command_for("claude", "claude-sonnet-4-6")
        self.assertIn("--strict-mcp-config", claude)
        self.assertEqual(claude[claude.index("--tools") + 1], "")
        codex = command_for("codex", "gpt-5.4")
        self.assertIn("--ignore-user-config", codex)
        self.assertIn("read-only", codex)
