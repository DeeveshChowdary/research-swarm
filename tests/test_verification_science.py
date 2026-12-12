import unittest

from research_swarm.verification import (AcceptancePolicy, ModelOpinion, ResultBuilder, Sandbox, Supervisor, verify_artifact)
from research_swarm.verification.cases.code_problems import problems
from research_swarm.verification.cases.scientific_cases import materialise, scientific_cases
from research_swarm.verification.math_check import verify_math
from research_swarm.verification.stats_check import t_quantile, t_two_sided_p
from research_swarm.verification.suite import metrics, run_code, run_science
from research_swarm.verification.workflow import evaluate_artifact, evaluate_reports


class AdversarialArtifactTests(unittest.TestCase):
    """Every artifact in the benchmark yields the status and finding codes recorded with it."""

    @classmethod
    def setUpClass(cls):
        cls.sandbox = Sandbox()

    def test_all_cases(self):
        for case in scientific_cases():
            with self.subTest(case=case.id):
                report = verify_artifact(materialise(case, self.sandbox), self.sandbox)
                self.assertEqual(report["status"], case.expected, [f["code"] for f in report["findings"]])
                found = {f["code"] for f in report["findings"]}
                if len(case.codes) > 1:
                    self.assertTrue(found & set(case.codes), found)
                else:
                    self.assertTrue(set(case.codes) <= found, found)

    def test_cases_cover_the_required_flaw_families(self):
        categories = {c.category for c in scientific_cases()}
        self.assertTrue({"math", "statistics", "benchmark", "reproducibility", "claims", "references", "novelty"} <= categories)
        for category in categories:
            subset = [c for c in scientific_cases() if c.category == category]
            self.assertTrue(any(c.flawed for c in subset), category)
        self.assertTrue(any(not c.flawed for c in scientific_cases()))

    def test_heldout_split_is_disjoint_from_dev(self):
        dev = {c.id for c in scientific_cases("dev")}
        held = {c.id for c in scientific_cases("heldout")}
        self.assertFalse(dev & held)
        self.assertTrue(held)


class NumericsTests(unittest.TestCase):
    def test_student_t_reference_values(self):
        self.assertAlmostEqual(t_two_sided_p(2.0, 10), 0.0734, places=3)
        self.assertAlmostEqual(t_quantile(0.975, 10), 2.228, places=2)
        self.assertAlmostEqual(t_quantile(0.975, 1000), 1.962, places=2)

    def test_math_parser_never_evaluates_python(self):
        report = verify_math({"kind": "identity", "id": "inject", "lhs": "__import__('os').system('true')", "rhs": "0"})
        self.assertEqual(report["status"], "rejected")
        self.assertIn("math.parse_error", {f["code"] for f in report["findings"]})

    def test_exact_arithmetic_has_no_float_tolerance(self):
        report = verify_math({"kind": "identity", "id": "tiny", "lhs": "x + 1/1000000000000", "rhs": "x"})
        self.assertEqual(report["status"], "rejected")


class SupervisorTests(unittest.TestCase):
    def report(self, contract="code_correctness", status="verified", assurance="tested", tier="strong"):
        builder = ResultBuilder(contract, "subject")
        builder.assurance = assurance
        builder.test("t", "unit", status != "rejected")
        if status == "inconclusive":
            builder.add("claim.requires_human_judgment", "needs a person")
        report = builder.build()
        report["evidence_quality"] = {"tier": tier, "met": [], "missing": []}
        return report

    def decide(self, reports, opinions=(), **policy):
        return Supervisor(AcceptancePolicy(**policy)).decide("subject", reports, list(opinions))

    def test_approval_never_upgrades(self):
        approve = ModelOpinion("m", "approve", "looks fine")
        rejected = self.report(status="rejected")
        decision = self.decide([rejected], [approve])
        self.assertEqual(decision["status"], "rejected")
        self.assertEqual(decision["disagreements"][0]["type"], "model_approves_but_not_verified")

    def test_approval_does_not_rescue_inconclusive(self):
        decision = self.decide([self.report(status="inconclusive")], [ModelOpinion("m", "approve", "ok")] * 3)
        self.assertEqual(decision["status"], "inconclusive")

    def test_objection_downgrades_verified_but_cannot_reject(self):
        decision = self.decide([self.report()], [ModelOpinion("m", "reject", "I doubt it")])
        self.assertEqual(decision["status"], "inconclusive")
        self.assertEqual(decision["disagreements"][0]["type"], "model_objection_open")

    def test_majority_of_models_is_not_counted(self):
        approvals = [ModelOpinion(f"m{i}", "approve", "ok") for i in range(5)]
        self.assertEqual(self.decide([self.report(status="rejected")], approvals)["status"], "rejected")

    def test_missing_required_contract_blocks_verification(self):
        decision = self.decide([self.report()], required_contracts=("code_correctness", "statistical_validity"))
        self.assertNotEqual(decision["status"], "verified")

    def test_weak_assurance_cannot_verify_an_empirical_contract(self):
        weak = self.report("statistical_validity", assurance="consistent")
        self.assertNotEqual(self.decide([weak])["status"], "verified")

    def test_low_evidence_quality_blocks_verification(self):
        self.assertNotEqual(self.decide([self.report(tier="weak")])["status"], "verified")

    def test_decision_is_reproducible(self):
        reports = [self.report()]
        self.assertEqual(self.decide(reports)["sha256"], self.decide(reports)["sha256"])

    def test_novelty_is_never_verified(self):
        report = verify_artifact({"kind": "novelty", "id": "n", "corpus": [], "contribution": {
            "statement": "x", "keywords": ["unprecedented"], "year": 2024, "claims_priority": True}, "search": {}})
        self.assertNotEqual(report["status"], "verified")
        record = evaluate_reports("n", [report], opinions=[ModelOpinion("m", "approve", "novel")])
        self.assertNotEqual(record["decision"]["status"], "verified")

    def test_evaluate_artifact_record_shape(self):
        record = evaluate_artifact({"kind": "identity", "id": "diff-squares", "lhs": "(x+y)*(x-y)", "rhs": "x^2-y^2"})
        self.assertEqual(record["summary"]["status"], "verified")
        self.assertEqual(record["task"]["contract"], "mathematical_correctness")


class MetricsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.sandbox = Sandbox()

    def test_full_pipeline_catches_what_examples_miss(self):
        rows = run_code("dev", self.sandbox, only={"lis", "count_pairs"})
        examples = metrics([r for r in rows if r["system"] == "examples-only"], "rejected")
        full = metrics([r for r in rows if r["system"] == "full"], "rejected")
        self.assertEqual(examples["detection_rate"], 0.0)
        self.assertEqual(full["detection_rate"], 1.0)
        self.assertEqual(full["false_alarm_rate"], 0.0)

    def test_every_buggy_implementation_passes_its_published_examples(self):
        from research_swarm.verification.code_check import CodeVerifier, Implementation
        verifier = CodeVerifier(self.sandbox)
        for problem in problems():
            for bug in problem.buggy:
                with self.subTest(problem=problem.id, bug=bug.name):
                    report, _ = verifier.verify(problem.spec, Implementation(bug.name, {"solution.py": bug.source}, function=problem.function),
                                                strategies=("examples",))
                    self.assertEqual(report["tests"]["failed"], 0)

    def test_science_rows_record_expected_codes(self):
        rows = run_science("dev", self.sandbox, only={"stat-fudged-p", "math-valid-derivation"})
        by_id = {r["unit"]: r for r in rows}
        self.assertTrue(by_id["stat-fudged-p"]["exact"] and by_id["stat-fudged-p"]["codes_ok"])
        self.assertFalse(by_id["math-valid-derivation"]["flawed"])


if __name__ == "__main__":
    unittest.main()
