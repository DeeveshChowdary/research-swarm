import json
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from research_swarm import campaign, tournament
from research_swarm.gateways import AIHorde
from research_swarm.model import SwarmError
from research_swarm.orchestrator import Orchestrator
from research_swarm.store import Store
from research_swarm.tournament_experiment import _validate_design, compare
from research_swarm.verification.sandbox import SandboxResult

PAPERS = {key: {"id": key, "title": "Synthetic fixture paper " + key, "abstract": "Fixture only.",
               "url": f"https://example.com/{key}"} for key in ("p1", "p2", "p3")}
IDEA = {"title": "Fixture mechanism", "hypothesis": "Apply an exact streaming order test.",
        "gap": "Bound the amount of repeated work.", "experiment": "Compare matched finite cases.",
        "metric": "Number of checked items.", "falsifier": "Any output disagreement.", "citations": ["p1", "p2"]}
REVIEW = {"challenge": "Compare the alternate pruning rule.", "boundary": "Only bounded instances.",
          "verdict": "distinct_in_sample", "novelty_evidence": 2, "feasibility": 3, "impact": 1,
          "citations": ["p1", "p3"]}


def source(topic):
    return {"topic": topic, "papers": PAPERS, "retrieval": []}


def native(owner, _docker, _work, prompt, *, effort=None):
    if "independently delegate" in prompt:
        title = "Independent candidate" if owner == "claude" else "Initial first"
        return json.dumps({"topic": title, "rationale": "A bounded collision test differs from the known methods."})
    return json.dumps({"approvals": {"topic-01": True, "topic-02": False, "topic-03": True},
                       "assessment": "Compare the highest-ranked independently approved options first."})


class FixtureGateway:
    def chat(self, worker, request, audit):
        audit({"gateway": worker["gateway"], "provider": worker["provider"], "model": worker["model"],
               "status": "passed", "observed": {"model": worker["model"]}, "quota": {}, "usage": {}})
        answer = IDEA if "Propose one concrete algorithm" in request["messages"][0]["content"] else REVIEW
        return {"choices": [{"message": {"content": json.dumps(answer)}}]}


class TournamentTest(unittest.TestCase):
    def test_dynamic_delegation_distinct_reviewers_and_repeatable_selection(self):
        objective = "Test objective supplied at runtime"
        with tempfile.TemporaryDirectory() as temp, closing(Store(Path(temp))) as store, patch(
            "research_swarm.tournament._lookup", side_effect=source
        ), patch("research_swarm.tournament.c._native", side_effect=native), patch(
            "research_swarm.tournament.adapter", return_value=FixtureGateway()
        ):
            run = tournament.start(store, objective, ["Initial first", "Initial second"], 10, 8)
            self.assertEqual(store.run(run)["spec"]["objective"], objective)
            swarm = Orchestrator(store)
            swarm.resume(run, allow_subscription=True)
            record = swarm.status(run)
            self.assertEqual(record["status"], "succeeded", record.get("error"))
            final = record["verification"]
            self.assertEqual(len(final["ranked"]), 3)
            self.assertEqual(final["selection"], "topic-01")
            self.assertEqual(final["publication"], "hypothesis-only")
            for row in final["ranked"]:
                lane = row["lane"]
                attempts = {a["task"]: a["identity"]["model"] for a in store.attempts(run)
                            if a["task"] in [lane + "-idea", lane + "-review"] and a["status"] == "passed"}
                self.assertNotEqual(attempts[lane + "-idea"], attempts[lane + "-review"])
            self.assertTrue(swarm.replay(run)["passed"])
            self.assertEqual(store.run_metrics(run)["calls"], 6)
            self.assertIn("Independent candidate", [row["topic"] for row in final["ranked"]])

    def test_citations_and_independent_objections_are_required(self):
        with self.assertRaisesRegex(SwarmError, "unverified source"):
            tournament._proposal(json.dumps({**IDEA, "citations": ["p1", "fabricated"]}), PAPERS)
        with self.assertRaisesRegex(SwarmError, "independent"):
            tournament._review(json.dumps({**REVIEW, "citations": IDEA["citations"]}), PAPERS, IDEA)
        self.assertIsNone(tournament._recommend([{"eligible": True, "lane": "a"}], {"claude": {"a": True},
                                                                                "codex": {"a": False}}))

    def test_pause_preserves_checkpoints_and_requires_subscription(self):
        with tempfile.TemporaryDirectory() as temp, closing(Store(Path(temp))) as store, patch(
            "research_swarm.tournament.c._native", side_effect=native
        ):
            run = tournament.start(store, "Public study objective", [], 10, 8)
            store.save_setting("campaign-pause:" + run, True)
            swarm = Orchestrator(store)
            with self.assertRaisesRegex(SwarmError, "included subscription"):
                swarm.resume(run, allow_paid=True)
            swarm.resume(run, allow_subscription=True)
            self.assertEqual(swarm.status(run)["status"], "paused")
            self.assertFalse(store.attempts(run))

    def test_isolated_experiment_reports_negative_and_checks_baseline(self):
        source = 'def solve(x): return {"answer": x, "cost": 2}'
        plan = _validate_design({"contract": "Return exactly the integer supplied in JSON.", "baseline": source,
                                 "threshold": .9, "cases": [{"input": x, "expected": x} for x in range(5)]})

        class Game:
            config = {"experiment_image": "sha256:fixture"}
            docker = object()

            def read(self, task):
                return plan if task == "design" else {"source": source}

        baseline = [{"answer": x, "cost": 2} for x in range(5)]
        candidate = [{"answer": x, "cost": 1} for x in range(5)]
        candidate[2]["answer"] = -1
        with patch("research_swarm.tournament_experiment.Sandbox") as sandbox:
            sandbox.return_value.run_python.side_effect = [
                SandboxResult(0, json.dumps(values), "", isolation="container")
                for values in [baseline, candidate, baseline, candidate]
            ]
            report = compare(Game())
        self.assertEqual(report["mismatches"], [2])
        self.assertFalse(report["passed"])
        self.assertTrue(report["reported_cost_gate"])

    def test_community_adapter_requires_explicit_public_research_scope(self):
        prompt = "Research opportunity review (public sources only):\nTopic: inference systems"
        body = {"messages": [{"role": "user", "content": prompt}], "max_tokens": 1200}
        plain = AIHorde(tournament.remote_trial.GATEWAY)
        with self.assertRaisesRegex(SwarmError, "fixed public"):
            plain._request("/chat/completions", body)
        public = AIHorde(tournament.remote_trial.GATEWAY, public_tournament=True)
        with self.assertRaisesRegex(SwarmError, "fixed public"):
            public._request("/chat/completions", {**body, "messages": [{"role": "user", "content": "Archive excerpt"}]})
        with patch.object(public, "_http", return_value=({"choices": []}, {})) as wire:
            public._request("/chat/completions", body)
        self.assertEqual(wire.call_args.args[2], {})
