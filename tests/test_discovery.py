"""Offline scholarly API and independent research worker acceptance fixtures."""

from contextlib import closing
import io
import json
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch
from urllib.error import HTTPError

from research_swarm import discovery, managed, provider_pool
from research_swarm.model import SwarmError, canonical, validate_spec
from research_swarm.orchestrator import Orchestrator
from research_swarm.pool import scope
from research_swarm.store import Store
from research_swarm.verification.integration import assess


def corpus():
    def search(endpoint, parameters):
        keys = list(discovery.TRACKS.values())
        if endpoint == discovery.CROSSREF:
            i = next(i for i, triplet in enumerate(keys) if triplet[2] == parameters["query.bibliographic"])
            return canonical({"message": {"items": [{"DOI": f"10.1234/paper{i}", "title": ["A proceedings paper"],
                "type": "proceedings-article", "issued": {"date-parts": [[2024]]}}]}}).encode()
        term = parameters["search_query"]
        i = next(i for i, triplet in enumerate(keys) if term in triplet) * 4
        if term in [group[1] for group in keys]:
            i += 2
        return ('<feed xmlns="http://www.w3.org/2005/Atom">' + "".join(
            f"<entry><id>https://arxiv.org/abs/2403.{n:05d}v2</id><title>Serving paper {n}</title>"
            "<summary>Inference efficiency evidence.</summary><published>2024-03-01</published></entry>"
            for n in range(i + 1, i + 3)) + "</feed>").encode()
    return discovery.retrieve(fetch=search, pause=lambda delay: None)


def proposal(track, papers):
    return {"title": "Cache transfer under load", "hypothesis": "Adaptive transfer reduces tail latency.",
            "gap": "The papers leave mixed workloads untested.", "experiment": "Replay a trace against fixed transfer.",
            "metric": "p99 latency", "falsifier": "Reject if median latency rises.",
            "citations": sorted(discovery.source_ids(papers, track, "proposal"))[:2]}


def review(track, papers):
    return {"challenge": "Check overlap with published serving policies.", "boundary": "Mixed load remains uncertain.",
            "verdict": "uncertain", "novelty_evidence": 1, "feasibility": 3, "impact": 2,
            "citations": sorted(discovery.source_ids(papers, track, "review"))[:2]}


class DiscoveryTests(unittest.TestCase):
    def test_wrapped_and_aliased_output_is_accepted_once(self):
        fields = ["title", "experiment"]
        response = 'Here is the answer.\n```JSON\n{"title":"Technique","test":"Compare a baseline"}\n```'
        self.assertEqual(discovery.decode_completion(response, fields),
                         {"title": "Technique", "experiment": "Compare a baseline"})
        with self.assertRaisesRegex(SwarmError, "exactly one"):
            discovery.decode_completion(response + ' ["Another", "Compare a baseline"]', fields)

    def test_fabricated_id_and_missing_adversarial_source_are_rejected(self):
        papers = corpus()
        spec = validate_spec(discovery.spec(papers, [["one"], ["two"]]))
        outputs = {prefix + "-" + track + ".json": canonical(function(track, papers))
                   for track in discovery.TRACKS for prefix, function in (("propose", proposal), ("review", review))}
        for output, citations in (("propose-cache.json", ["2403.00005", "2403.12345"]),
                                   ("review-cache.json", proposal("cache", papers)["citations"])):
            value = json.loads(outputs[output])
            value["citations"] = citations
            results = assess(spec, {**outputs, output: canonical(value)}, {"checks": []}, None, {})
            self.assertEqual(next(row for row in results if row["subject"] + ".json" == output)["status"], "rejected")

    def test_literature_worker_dependencies_retries_quota_and_replay(self):
        papers = corpus()
        settings = {name: managed.settings(name) for name in ("kilo-gateway", "ovh-ai-endpoints")}
        workers = [managed.worker_for("kilo-gateway", "example/model:free"),
                   managed.worker_for("ovh-ai-endpoints", "example/alternative"),
                   managed.worker_for("kilo-gateway", "example/failover:free"),
                   managed.worker_for("ovh-ai-endpoints", "example/second-alternative")]
        received = []

        def inference(client, endpoint, request, headers, **kwargs):
            self.assertEqual(headers, {})
            if endpoint == "/models":
                rows = [{"id": w["route"], "pricing": {"prompt": "0", "completion": "0"},
                         "max_completion_tokens": 4096} for w in workers if w["provider"] == client.service]
                return {"data": rows}, {}
            prompt = request["messages"][0]["content"]
            is_review = prompt.startswith(discovery.REVIEW)
            track = next(track for track in discovery.TRACKS if f"/ {track}." in prompt)
            received.append((request["model"], is_review, track))
            if request["model"] == workers[0]["route"]:
                raise HTTPError(client.base, 429, "Quota", {"Retry-After": "60"}, io.BytesIO(b"{}"))
            answer = (review if is_review else proposal)(track, papers)
            return {"model": request["model"], "choices": [{"message": {"content": canonical(answer)}}]}, {}

        with (tempfile.TemporaryDirectory() as root, closing(Store(Path(root))) as store,
              patch.object(managed.Managed, "_http", inference)):
            for provider, config in settings.items():
                group = [worker for worker in workers if worker["provider"] == provider]
                store.save_setting("managed:" + provider, {"connected": True, "workers": group,
                                                          "credential_version": None})
                for worker in group:
                    store.save_benchmark(scope(worker, config), {"tested": time.time(), "checks": {"document_format": True},
                                                                  "calls": []})
            raw, lanes = provider_pool.discovery_configuration(store, settings)
            swarm = Orchestrator(store)
            run = swarm.start(discovery.spec(papers, lanes), raw, fixture=True)
            swarm.resume(run)
            self.assertEqual(store.run(run)["status"], "succeeded")
            self.assertTrue(any(row["status"] == "unavailable" for row in store.attempts(run)))
            self.assertEqual({entry["provider"] for entry in store.events(run) if entry["event"] == "gateway_call"},
                             set(settings))
            self.assertTrue(any(entry["event"] == "worker_failover" for entry in store.events(run)))
            for track in discovery.TRACKS:
                self.assertLess(next(i for i, (_, r, t) in enumerate(received) if not r and t == track),
                                next(i for i, (_, r, t) in enumerate(received) if r and t == track))
            expected = len(received)
            self.assertTrue(swarm.replay(run)["passed"])
            self.assertEqual(len(received), expected)
            artifacts = Path(root) / run / "published" / "artifacts"
            report = discovery.report(store.run(run)["spec"], {file.name: file.read_text() for file in artifacts.iterdir()})
            self.assertIn("https://arxiv.org/abs/2403.", report)
            self.assertIn("https://doi.org/10.1234/paper", report)
            self.assertIn("Hypotheses ranked", report)

    def test_missing_real_search_coverage_disallows_report(self):
        with self.assertRaisesRegex(SwarmError, "Insufficient independently retrieved literature"):
            discovery.retrieve(fetch=lambda *_: b"{}", pause=lambda delay: None)
