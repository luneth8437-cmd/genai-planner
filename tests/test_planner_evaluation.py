"""Offline checks for evaluation arithmetic and real-repository adapters."""
from contextlib import redirect_stdout, redirect_stderr
from copy import deepcopy
from io import StringIO
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.dont_write_bytecode = True
PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT / "src"))
import planner_evaluation as evaluation

FIXTURES = PROJECT / "tests" / "fixtures" / "evaluation"


def normalization_case():
    return deepcopy(evaluation.read_suite(FIXTURES / "normalization.json")["cases"][0])


def conflict_case():
    return deepcopy(evaluation.read_suite(FIXTURES / "conflicts.json")["cases"][0])


def conflict_prediction(case):
    return {"conflicts": deepcopy(case["expected"]["conflicts"]),
            "needs_review": [{"change_id": cid} for cid in case["expected"]["needs_review"]]}


class EvaluationTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch("socket.socket.connect", side_effect=AssertionError("offline")))
        self.enterContext(patch("planner._write_json", side_effect=AssertionError("no production writes")))

    def test_equivalent_offsets_are_same_instant(self):
        case = normalization_case()
        actual = dict(case["expected"], due_at="2030-11-30T23:59:00+01:00")
        result = evaluation.evaluate_normalization([case], lambda _: actual)
        self.assertEqual(result["metrics"]["exact_case_rate"], 1)
        self.assertEqual(result["metrics"]["linked_deadline"]["tp"], 1)

    def test_wrong_course_cannot_get_credit_for_correct_deadline(self):
        case = normalization_case()
        actual = dict(case["expected"], course_key="IMG0002")
        result = evaluation.evaluate_normalization([case], lambda _: actual)
        scores = result["metrics"]["linked_deadline"]
        self.assertEqual((scores["tp"], scores["fp"], scores["fn"]), (0, 1, 1))
        self.assertEqual(result["error_counts"], {"COURSE_ALIGNMENT": 1})

    def test_wrong_time_is_both_false_positive_and_false_negative(self):
        case = normalization_case()
        actual = dict(case["expected"], due_at="2030-11-30T21:59:00Z")
        result = evaluation.evaluate_normalization([case], lambda _: actual)
        self.assertEqual(result["metrics"]["linked_deadline"]["fp"], 1)
        self.assertEqual(result["metrics"]["linked_deadline"]["fn"], 1)

    def test_unknown_course_is_not_a_linked_deadline(self):
        case = normalization_case()
        actual = dict(case["expected"], course_key=None)
        result = evaluation.evaluate_normalization([case], lambda _: actual)
        scores = result["metrics"]["linked_deadline"]
        self.assertEqual((scores["tp"], scores["fp"], scores["fn"]), (0, 0, 1))
        case["expected"] = actual
        result = evaluation.evaluate_normalization([case], lambda _: actual)
        self.assertIsNone(result["metrics"]["linked_deadline"]["f1"])

    def test_date_only_cannot_be_replaced_with_invented_time(self):
        case = deepcopy(evaluation.read_suite(FIXTURES / "normalization.json")["cases"][2])
        actual = dict(case["expected"], due_at="2030-11-30T22:59:00Z", due_precision="datetime")
        result = evaluation.evaluate_normalization([case], lambda _: actual)
        self.assertEqual(result["metrics"]["linked_deadline"]["fp"], 1)
        self.assertIn("DATE_PRECISION", result["error_counts"])

    def test_exception_is_a_miss_and_does_not_echo_input(self):
        case = normalization_case()
        def broken(_):
            raise RuntimeError("DO_NOT_ECHO_EXTERNAL_TEXT")
        result = evaluation.evaluate_normalization([case], broken)
        self.assertEqual(result["metrics"]["linked_deadline"]["fn"], 1)
        self.assertEqual(result["error_counts"]["TARGET_EXCEPTION"], 1)
        self.assertNotIn("DO_NOT_ECHO_EXTERNAL_TEXT", json.dumps(result))

    def test_predictor_sees_input_only_and_receives_a_copy(self):
        case = normalization_case()
        before = deepcopy(case)
        def predict(record):
            self.assertNotIn("expected", record)
            record["title"] = "mutated"
            return deepcopy(case["expected"])
        evaluation.evaluate_normalization([case], predict)
        self.assertEqual(case, before)

    def test_undefined_denominators_are_null_not_one(self):
        self.assertEqual(evaluation.prf(0, 0, 0),
                         {"tp": 0, "fp": 0, "fn": 0, "precision": None, "recall": None, "f1": None})

    def test_duplicate_conflicts_are_false_positives(self):
        case = conflict_case()
        predicted = conflict_prediction(case)
        predicted["conflicts"] *= 3
        result = evaluation.evaluate_conflicts([case], lambda _: predicted)
        scores = result["metrics"]["conflicts"]
        self.assertEqual((scores["tp"], scores["fp"], scores["fn"]), (1, 2, 0))
        self.assertEqual(result["error_counts"]["SPURIOUS_CONFLICTS"], 2)

    def test_volatile_metadata_and_affected_order_do_not_change_score(self):
        case = conflict_case()
        case["expected"]["conflicts"][0]["affected"] = ["a", "b"]
        predicted = conflict_prediction(case)
        predicted["conflicts"][0].update(affected=["b", "a"], id="changing-hash", explanation="free text")
        predicted["generated_at"] = "variable timestamp"
        result = evaluation.evaluate_conflicts([case], lambda _: predicted)
        self.assertEqual(result["metrics"]["exact_case_rate"], 1)

    def test_wrong_affected_id_is_a_miss_and_false_positive(self):
        case = conflict_case()
        predicted = conflict_prediction(case)
        predicted["conflicts"][0]["affected"] = ["different-task"]
        result = evaluation.evaluate_conflicts([case], lambda _: predicted)
        scores = result["metrics"]["conflicts"]
        self.assertEqual((scores["tp"], scores["fp"], scores["fn"]), (0, 1, 1))

    def test_review_routing_is_scored_separately(self):
        case = deepcopy(evaluation.read_suite(FIXTURES / "conflicts.json")["cases"][2])
        result = evaluation.evaluate_conflicts([case], lambda _: {"conflicts": [], "needs_review": []})
        self.assertEqual(result["metrics"]["needs_review"]["fn"], 1)
        self.assertEqual(result["metrics"]["conflicts"]["fp"], 0)
        self.assertEqual(result["metrics"]["exact_case_rate"], 0)

    def test_bad_conflict_report_is_not_counted_as_a_pass(self):
        case = conflict_case()
        result = evaluation.evaluate_conflicts([case], lambda _: {})
        self.assertEqual(result["error_counts"]["TARGET_EXCEPTION"], 1)
        self.assertEqual(result["metrics"]["conflicts"]["fn"], 1)

    def test_duplicate_case_ids_and_incomplete_gold_are_rejected(self):
        case = normalization_case()
        with self.assertRaises(ValueError):
            evaluation.evaluate_normalization([case, case], lambda _: {})
        del case["expected"]["issues"]
        with self.assertRaises(ValueError):
            evaluation.evaluate_normalization([case], lambda _: {})

    def test_real_adapters_run_without_network_or_production_writes(self):
        for name, count in (("normalization", 8), ("conflicts", 7)):
            with self.subTest(suite=name):
                result = evaluation.run_suite(name)
                self.assertEqual(result["metrics"]["case_count"], count)
                self.assertTrue(result["synthetic"])
                self.assertEqual(len(result["fixture_sha256"]), 64)
                # This checks that the adapter ran. Semantic behavior remains in
                # the benchmark report, so future product changes can expose errors.
                self.assertTrue(all("passed" in row for row in result["cases"]))

    def test_policy_probe_stays_out_of_default_benchmark(self):
        data = evaluation.read_suite(FIXTURES / "conflicts.json")
        probe = evaluation.read_suite(FIXTURES / "conflicts_policy_probe.json")
        self.assertFalse(any(c.get("policy_assumption") for c in data["cases"]))
        self.assertEqual(len(probe["cases"]), 1)
        self.assertIn("待团队确认", probe["cases"][0]["policy_assumption"])

    def test_cli_writes_only_when_out_is_explicit(self):
        with redirect_stdout(StringIO()), patch.object(Path, "mkdir", side_effect=AssertionError("no writes")), \
                patch.object(Path, "write_text", side_effect=AssertionError("no writes")):
            code = evaluation.main(["--suite", "all"])
        self.assertEqual(code, 0)
        with tempfile.TemporaryDirectory() as temp:
            out = Path(temp) / "report"
            with redirect_stdout(StringIO()):
                code = evaluation.main(["--suite", "all", "--out", str(out)])
            self.assertEqual(code, 0)
            report = json.loads((out / "report.json").read_text(encoding="utf-8"))
            self.assertEqual(len(report["suites"]), 2)
            self.assertTrue((out / "errors.csv").read_bytes().startswith(b"\xef\xbb\xbf"))

    def test_invalid_gold_exit_code_is_two(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "invalid.json"
            path.write_text('{"version": 1, "cases": []}', encoding="utf-8")
            with redirect_stderr(StringIO()):
                code = evaluation.main(["--suite", "conflicts", "--cases", str(path)])
            self.assertEqual(code, 2)

    def test_fail_on_errors_exit_code_is_one(self):
        fake = {"suite": "conflicts", "dataset_id": "fake", "synthetic": True,
                "metrics": {}, "error_counts": {"MISSED_CONFLICTS": 1},
                "errors": [{"code": "MISSED_CONFLICTS"}]}
        with patch.object(evaluation, "run_suite", return_value=fake), redirect_stdout(StringIO()):
            self.assertEqual(evaluation.main(["--suite", "conflicts", "--fail-on-errors"]), 1)


if __name__ == "__main__":
    unittest.main()
