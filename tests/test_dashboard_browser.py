"""Opt-in browser checks for the real local server using Playwright."""

import json
import os
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from research_swarm.dashboard import Dashboard, make_server


@unittest.skipUnless(os.environ.get("SWARM_BROWSER_TESTS") == "1", "Set SWARM_BROWSER_TESTS=1 to run browser checks")
class BrowserTests(unittest.TestCase):
    def setUp(self):
        from playwright.sync_api import sync_playwright

        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.playwright = sync_playwright().start()
        self.addCleanup(self.playwright.stop)
        settings = {"headless": True}
        binary = os.environ.get("SWARM_BROWSER_BINARY")
        if binary:
            settings["executable_path"] = binary
        self.browser = self.playwright.chromium.launch(**settings)
        self.addCleanup(self.browser.close)

    def start(self, config=None, **kwargs):
        dashboard = Dashboard(Path(self.directory.name), config, **kwargs)
        self.addCleanup(dashboard.close)
        server = make_server(dashboard, 0)
        return self.listen(server)

    def listen(self, server):
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)
        return f"http://127.0.0.1:{server.server_port}"

    def test_objective_progress_attempts_artifacts_and_replay(self):
        from playwright.sync_api import expect

        address = self.start()
        page = self.browser.new_page(viewport={"width": 1440, "height": 1000}, accept_downloads=True)
        self.addCleanup(page.close)
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.on("console", lambda message: errors.append(message.text) if message.type == "error" else None)
        page.goto(address)
        expect(page.get_by_role("heading", name="Research runs")).to_be_visible()
        expect(page.get_by_role("radio", name="Live")).to_be_disabled()
        objective = "Compare prefix lookup with exact lookup. <img src=x onerror=alert(1)>"
        page.get_by_role("textbox", name="Research objective").fill(objective)
        page.get_by_role("button", name="Start demo run").click()
        expect(page.get_by_role("heading", name=objective)).to_be_visible(timeout=6000)
        expect(page.get_by_text("Demo · Mock agents")).to_be_visible()
        expect(page.locator(".task-node.running").first).to_be_visible(timeout=7500)
        expect(page.locator(".agent-chip.active").first).to_contain_text("Mock")
        expect(page.locator(".run-header .badge.succeeded")).to_have_text("Completed", timeout=10000)
        expect(page.get_by_label("Task dependency graph")).to_be_visible()
        screenshot = os.environ.get("SWARM_BROWSER_SCREENSHOT_DIR")
        if screenshot:
            page.screenshot(path=str(Path(screenshot) / "swarm-dashboard.png"), full_page=True)

        page.get_by_role("tab", name="Attempts").click()
        expect(page.get_by_text("Simulated provider quota exhausted (429)")).to_be_visible()
        expect(page.get_by_text("Attempt 2")).to_be_visible()
        page.get_by_role("tab", name="Artifacts").click()
        expect(page.locator(".artifact-preview").get_by_text(objective)).to_be_visible()
        expect(page.locator(".artifact-preview img")).to_have_count(0)
        with page.expect_download() as selected:
            page.get_by_role("link", name="Download").click()
        self.assertEqual(selected.value.suggested_filename, "summary.md")
        page.get_by_role("button", name="evaluation.md").click()
        expect(page.get_by_role("heading", name="Evaluation", exact=True)).to_be_visible()
        page.get_by_role("tab", name="Logs").click()
        expect(page.get_by_text("Verified artifacts published")).to_be_visible()
        page.get_by_role("tab", name="Verification").click()
        expect(page.get_by_text("3 deliverables match the document contract.")).to_be_visible()
        page.get_by_role("button", name="Replay checks").click()
        expect(page.get_by_text("Replay reproduced the result hash.")).to_be_visible(timeout=8000)
        page.get_by_role("link", name="View evidence and counterexamples").click()
        expect(page.get_by_role("heading", name="Verification", exact=True)).to_be_visible()
        expect(page.get_by_role("heading", name="Acceptance criteria")).to_be_visible()
        expect(page.get_by_text("Mock agents", exact=True).first).to_be_visible()
        page.get_by_role("link", name="Open swarm run").click()
        page.get_by_role("tab", name="Verification").click()
        page.get_by_role("tab", name="Verification").press("Home")
        expect(page.get_by_role("tab", name="Swarm")).to_have_attribute("aria-selected", "true")

        page.set_viewport_size({"width": 390, "height": 844})
        expect(page.get_by_role("heading", name="Research runs")).to_be_visible()
        self.assertTrue(page.evaluate("document.documentElement.scrollWidth <= window.innerWidth"))
        if screenshot:
            page.screenshot(path=str(Path(screenshot) / "swarm-mobile.png"), full_page=True)
        self.assertFalse(errors, errors)

    def test_historical_campaign_preserves_provenance_and_artifact_navigation(self):
        from contextlib import closing

        from playwright.sync_api import expect

        from research_swarm import campaign
        from research_swarm.store import Store

        address = self.start()
        run = "b" * 16
        task = campaign.definition("publication", "Recorded pilot artifact", "git")
        source = {"url": "https://github.com/example/research/blob/abc/REPORT.md", "git_blob": "abc"}
        with closing(Store(Path(self.directory.name))) as store:
            store.add_run(run, {"objective": "Historical pilot fixture", "campaign": {
                "origin": "historical", "template": "test", "steps": [task],
            }}, {"supervisors": {}, "workers": [], "gateways": {}}, True)
            store.save(run, "output:publication", {**campaign.output({}, **{"REPORT.md": "# Frozen evidence\n"}),
                                                    "sources": {"REPORT.md": source}})
            campaign.emit(store, run, task, "passed", {"message": "Historical fixture"}, origin="historical")
            store.set_status(run, "succeeded")

        page = self.browser.new_page()
        self.addCleanup(page.close)
        page.goto(address + "#campaigns/" + run)
        expect(page.get_by_text("Historical evidence", exact=True)).to_be_visible()
        expect(page.get_by_text("Reconstructed", exact=True)).to_be_visible()
        expect(page.get_by_text("Original time unavailable", exact=False)).to_be_visible()
        expect(page.get_by_role("button", name="Resume campaign")).to_have_count(0)
        page.get_by_role("button", name="REPORT.md").click()
        expect(page.get_by_label("Artifact preview").get_by_role("heading", name="Frozen evidence")).to_be_visible()
        expect(page.get_by_role("link", name="Open pinned Git source")).to_have_attribute("href", source["url"])
        page.reload()
        expect(page.get_by_text("Historical evidence", exact=True)).to_be_visible()

    def test_tournament_form_and_dark_mode_preserve_public_objective(self):
        from contextlib import closing

        from playwright.sync_api import expect
        from research_swarm.store import Store

        address = self.start(allow_subscription=True)
        page = self.browser.new_page(color_scheme="dark")
        self.addCleanup(page.close)
        page.goto(address + "#campaigns")
        expect(page.locator("html")).to_have_attribute("data-theme", "dark")
        objective = "Compare independent exact token mapping mechanisms."
        page.get_by_label("Campaign objective").fill(objective)
        page.get_by_label("Initial topics, one per line").fill("Token boundaries\nDraft acceleration")
        page.get_by_label("Free API call budget").fill("12")
        page.get_by_label("Use included Claude and Codex allowance only", exact=False).check()
        with patch.object(Dashboard, "_queue") as queue:
            with page.expect_response(lambda r: r.request.method == "POST" and r.url.endswith("/api/campaigns")) as response:
                page.get_by_role("button", name="Start research campaign").click()
            run = response.value.json()["id"]
            queue.assert_called_once_with(run, "execute", subscription=True)
        expect(page.get_by_role("heading", name=objective)).to_be_visible()
        expect(page.get_by_role("button", name="Agent hierarchy", exact=True)).to_be_visible()
        with closing(Store(Path(self.directory.name))) as store:
            row = store.run(run)
            self.assertEqual(row["spec"]["objective"], objective)
            self.assertEqual(row["config"]["remote_budget"], 12)
            self.assertEqual(row["spec"]["campaign"]["seeds"], ["Token boundaries", "Draft acceleration"])

    def test_pool_changes_and_free_catalog(self):
        from playwright.sync_api import expect

        class Catalog(BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(b'{"data":[{"id":"swarm-python-free"},{"id":"unapproved-paid"}]}')

            def log_message(self, *args):
                pass

        keys = {
            "SWARM_CLAUDE_API_KEY": "test-a", "SWARM_CODEX_API_KEY": "test-b",
            "SWARM_OMNIROUTE_API_KEY": "test-gateway",
        }
        environment = patch.dict(os.environ, keys)
        environment.start()
        self.addCleanup(environment.stop)
        catalog = self.listen(ThreadingHTTPServer(("127.0.0.1", 0), Catalog))
        sample = Path(__file__).parents[1] / "examples" / "providers.json"
        config = json.loads(sample.read_text())
        address = self.start(config, catalog_url=catalog + "/v1")
        page = self.browser.new_page(viewport={"width": 1440, "height": 1000})
        self.addCleanup(page.close)
        page.goto(address)
        expect(page.get_by_role("radio", name="Live")).to_be_disabled()
        page.get_by_role("navigation").get_by_role("link", name="Model pool").click()
        expect(page.get_by_role("heading", name="Model pool", exact=True)).to_be_visible()
        expect(page.get_by_text("Claude Code", exact=True)).to_be_visible()
        expect(page.get_by_text("Codex", exact=True)).to_be_visible()
        page.get_by_role("button", name="Refresh catalog").click()
        expect(page.get_by_text("Advertised", exact=True)).to_have_count(1)
        expect(page.get_by_text("unapproved-paid")).to_have_count(0)
        expect(page.get_by_role("combobox", name="Free route").first).to_have_value("swarm-python-free")
        page.get_by_role("spinbutton", name="Priority").first.fill("29")
        page.get_by_role("button", name="Save pool").click()
        expect(page.get_by_text("Pool saved for future runs.")).to_be_visible()
        page.reload()
        expect(page.get_by_role("spinbutton", name="Priority").first).to_have_value("29")
        expect(page.get_by_role("combobox", name="Free route").first).to_have_value("swarm-python-free")
        screenshot = os.environ.get("SWARM_BROWSER_SCREENSHOT_DIR")
        if screenshot:
            page.screenshot(path=str(Path(screenshot) / "swarm-model-pool.png"), full_page=True)

    def test_strict_gateway_is_not_connected_until_checked(self):
        from playwright.sync_api import expect

        class Catalog(BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(b'{"data":[{"id":"groq/llama-3.1-8b-instant","context_window":32000}]}')

            def log_message(self, *args):
                pass

        gateway = self.listen(ThreadingHTTPServer(("127.0.0.1", 0), Catalog))
        sample = Path(__file__).parents[1] / "examples" / "live-providers.json"
        config = json.loads(sample.read_text())
        config["gateways"]["omniroute"]["catalog_url"] = gateway + "/v1"
        config["gateways"]["omniroute"]["simulation"] = True
        config["supervisors"] = {
            label: {"auth": "api_key", "model": "fixture", "image": "unused", "key_env": "TEST_GATEWAY"}
            for label in ("claude", "codex")
        }
        environment = patch.dict(os.environ, {"SWARM_OMNIROUTE_API_KEY": "synthetic-only"})
        environment.start()
        self.addCleanup(environment.stop)
        address = self.start(config)
        page = self.browser.new_page()
        self.addCleanup(page.close)
        page.goto(address + "#pool")
        expect(page.get_by_role("heading", name="Provider onboarding")).to_be_visible()
        expect(page.get_by_text("remote_only", exact=True)).to_be_visible()
        expect(page.get_by_role("combobox", name="Trial worker limit")).to_have_value("10")
        field = page.get_by_label("omniroute gateway token")
        field.fill("synthetic-session-token")
        page.get_by_role("button", name="Set session token").click()
        expect(page.get_by_text("Session token updated.", exact=False)).to_be_visible()
        expect(field).to_have_value("")
        expect(page.get_by_text("Unchecked", exact=True)).to_be_visible()
        expect(page.get_by_text("Catalog connected", exact=True)).to_have_count(0)
        page.get_by_role("button", name="Check connections").click()
        expect(page.get_by_text("Catalog connected", exact=True)).to_be_visible()
        expect(page.get_by_text("advertised", exact=True)).to_be_visible()
        expect(page.get_by_text("32,000 context tokens", exact=False)).to_be_visible()
        expect(page.get_by_text("tools passed", exact=True)).to_have_count(0)
