"""Optional integration test with real OpenHarness and a credential-free SSE server."""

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


@unittest.skipUnless(importlib.util.find_spec("openharness"), "Install pinned OpenHarness to run this test")
class OpenHarnessIntegration(unittest.TestCase):
    def test_upstream_tool_loop_against_mock_openai_gateway(self):
        requests = []

        class Gateway(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                requests.append((self.path, self.headers["Authorization"], body))
                step = len(requests)
                if step <= 2:
                    path = "../outside.txt" if step == 1 else "answer.txt"
                    delta = {"tool_calls": [{
                        "index": 0, "id": f"call_{step}", "type": "function",
                        "function": {"name": "write_file", "arguments": json.dumps({"path": path, "content": "42\n"})},
                    }]}
                    reason = "tool_calls"
                else:
                    delta = {"role": "assistant", "content": "Done."}
                    reason = "stop"
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                for choice in ({"delta": delta, "finish_reason": None}, {"delta": {}, "finish_reason": reason}):
                    chunk = {
                        "id": f"chatcmpl-{step}", "object": "chat.completion.chunk", "created": 1,
                        "model": "test-free-combo", "choices": [{"index": 0, **choice}],
                    }
                    self.wfile.write(("data: " + json.dumps(chunk) + "\n\n").encode())
                self.wfile.write(b"data: [DONE]\n\n")

        with ThreadingHTTPServer(("127.0.0.1", 0), Gateway) as server, tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "workspace"
            root.mkdir()
            outside = root.parent / "outside.txt"
            outside.write_text("untouched\n")
            project = Path(__file__).resolve().parents[1]
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                result = subprocess.run(
                    [sys.executable, "-m", "research_swarm.openharness_worker"], cwd=root,
                    text=True, capture_output=True, timeout=40,
                    input=json.dumps({
                        "route": "test-free-combo", "inputs": [], "outputs": ["answer.txt"], "prompt": "Write answer.",
                        "simulation": True,
                    }),
                    env={
                        **os.environ, "SWARM_GATEWAY_URL": f"http://127.0.0.1:{server.server_port}/v1",
                        "SWARM_GATEWAY_TOKEN": "synthetic-gateway-key", "NO_PROXY": "127.0.0.1",
                        "PYTHONPATH": str(project),
                    },
                )
            finally:
                server.shutdown()
                thread.join()
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual((root / "answer.txt").read_text(), "42\n")
            self.assertEqual(outside.read_text(), "untouched\n")

        self.assertEqual(len(requests), 3)
        self.assertEqual({path for path, _, _ in requests}, {"/v1/chat/completions"})
        self.assertEqual({auth for _, auth, _ in requests}, {"Bearer synthetic-gateway-key"})
        for _, _, request in requests:
            self.assertEqual(request["model"], "test-free-combo")
            self.assertEqual({tool["function"]["name"] for tool in request["tools"]},
                             {"read_file", "write_file", "edit_file"})
        self.assertEqual([json.loads(line) for line in result.stdout.splitlines()],
                         [{"tool": "write_file", "passed": False}, {"tool": "write_file", "passed": True}])


if __name__ == "__main__":
    unittest.main()
