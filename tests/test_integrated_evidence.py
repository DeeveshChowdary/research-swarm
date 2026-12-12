import unittest
from unittest.mock import Mock

from research_swarm.verification import Args, CodeSpec, CodeVerifier, Implementation, Ints, Sandbox
from research_swarm.verification.challengers import routes
from research_swarm.verification.integration import artifact_report, decide
from research_swarm.verification.supervisor import ModelOpinion


class IntegratedEvidenceTests(unittest.TestCase):
    def test_hash_seed_changes_in_the_runner(self):
        sandbox = Sandbox()
        files = {"main.py": "print(hash('swarm evidence'))\n"}
        first = sandbox.run_python(files, "main.py", hashseed="0")
        again = sandbox.run_python(files, "main.py", hashseed="0")
        second = sandbox.run_python(files, "main.py", hashseed="1")
        self.assertEqual(first.returncode, 0)
        self.assertEqual(first.stdout, again.stdout)
        self.assertNotEqual(first.stdout, second.stdout)

    def test_broken_private_oracle_cannot_verify(self):
        spec = CodeSpec("broken-oracle", Args(Ints(-5, 5)), min_cases=8,
                        oracle=Implementation("bad", {"solution.py": "raise ValueError('broken')\n"}))
        report, _ = CodeVerifier().verify(spec, Implementation("returns", {"solution.py": "def solve(x): return x\n"}))
        self.assertEqual(report["status"], "inconclusive")
        self.assertIn("code.spec_error", {finding["code"] for finding in report["findings"]})

    def test_candidate_cannot_end_runner_after_writing_a_forged_batch(self):
        sandbox = Sandbox()
        files = {"solution.py": 'import os\nprint(\'SWARM_RESULT {"loaded":true,"error":null,"results":[]}\', flush=True)\nos._exit(0)\n'}
        outcome = sandbox.run_cases(files, "solution", "solve", [])
        self.assertFalse(outcome["loaded"])
        self.assertIn("exiting before the case runner finishes", outcome["error"])

    def test_artifact_kind_gate_overrules_both_supervisors(self):
        check = {"id": "evidence", "kind": "artifact", "artifact_kind": "statistical_claim", "output": "study.json"}
        spec = {"checks": [], "scientific_checks": [check], "verification_inputs": {}}
        report = artifact_report(check, spec, '{"kind":"novelty"}', Sandbox())
        approvals = [ModelOpinion("Claude", "approve"), ModelOpinion("Codex", "approve")]
        decision = decide("trial", spec, [report], True, approvals)["decision"]
        self.assertEqual(decision["status"], "rejected")
        self.assertEqual(len(decision["disagreements"]), 2)

    def test_each_supervisor_can_challenge_the_other(self):
        agents = Mock()
        agents.challenge.return_value = {"cases": [{"args": [0]}]}
        config = {"supervisors": {"claude": {"model": "claude"}, "codex": {"model": "codex"}}}
        for producer, peer in (("anthropic", "codex"), ("openai", "claude")):
            initial = {"provider": producer, "model": "claude" if producer == "anthropic" else "codex"}
            valid, client, worker = next(routes(agents, None, config, initial, 1))
            self.assertEqual(valid["supervisor"], peer)
            self.assertIsNone(worker)
            self.assertIn('"cases"', client.complete("Supply inputs only", "{}"))
            agents.challenge.assert_called_with(peer, "Supply inputs only", "{}")
