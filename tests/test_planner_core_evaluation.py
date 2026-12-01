"""planner_core.evaluation 的离线单元测试：指标、四套基准、误差分类、报告结构与坏输入。

只依赖标准库，不联网、不写盘；按仓库习惯把 ``src`` 插进 ``sys.path``，关闭字节码写入，
可以直接用 ``python -I -B tests/test_planner_core_evaluation.py`` 运行。

本机沙箱里系统临时目录不可写，所以这里**不创建任何临时文件**：
「坏数据」用例全部在内存里构造；需要「文件内容不对 / 文件缺失」的场景用
``unittest.mock`` 替换 ``Path.read_text`` / ``Path.is_file``，跑的是真实的读取与校验代码。

故意保留的失败用例（``test_over_merge_is_reported`` 等）用来证明评价函数真的会红：
至少有一条用例把两条不同任务强行合并，断言 ``passed < case_count`` 且
``error_counts`` 里出现 ``E_N_*`` 码。
"""

import copy
import json
import sys
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

sys.dont_write_bytecode = True
PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT / "src"))

from planner_core.conflicts.engine import CONFLICT_RULES
from planner_core.core.config import SchedulingConfig
from planner_core.evaluation import (
    ERROR_TAXONOMY,
    TAXONOMY_VERSION,
    catalog,
    describe_error,
    run_all,
)
from planner_core.evaluation import harness, metrics
from planner_core.evaluation.suites import (
    run_conflicts,
    run_knowledge,
    run_normalization,
    run_scheduling,
)
from planner_core.normalization.engine import NORMALIZATION_CODES

FIXTURES = PROJECT / "tests" / "fixtures" / "planner_core"
REQUIRED_FILES = ("normalization.json", "conflicts.json", "knowledge.json")
ALL_FILES = REQUIRED_FILES + ("scheduling.json",)

#: 四套基准的文件名与执行器，报告里的顺序也按这个来。
SUITE_NAMES = ("normalization", "conflicts", "knowledge", "scheduling")


# ------------------------------------------------------------------ 通用工具

def read_dataset(name):
    """读一份基准 JSON（UTF-8）；测试和被测代码读同一份文件。"""
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def fixture_cases(name):
    """深拷贝某套基准的用例，避免测试之间互相污染。"""
    return copy.deepcopy(read_dataset(name)["cases"])


def serve_text(overlay):
    """把指定文件名的读取结果换成给定文本；不写任何文件。"""
    original = Path.read_text

    def fake(self, *args, **kwargs):
        if self.name in overlay:
            return overlay[self.name]
        return original(self, *args, **kwargs)

    return patch.object(Path, "read_text", fake)


def hide_files(*names):
    """让指定文件名看起来不存在；不删除任何文件。"""
    original = Path.is_file

    def fake(self):
        if self.name in names:
            return False
        return original(self)

    return patch.object(Path, "is_file", fake)


def scheduling_settings():
    """一份合法的 SchedulingConfig.to_dict() 结构（走 core.config 自己的校验）。"""
    return {"slot_minutes": 30, "day_start": "07:00", "day_end": "23:00",
            "daily_cap_minutes": 240}


def clean_plan():
    """一份满足全部硬约束的计划：两天、三段、不重叠、不越界、不超量。"""
    return {
        "week_start": "2026-11-30",
        "items": [
            {"task_id": "a", "date": "2026-11-30", "start": "08:00", "end": "09:00",
             "minutes": 60, "chunk_index": 0},
            {"task_id": "b", "date": "2026-11-30", "start": "09:00", "end": "10:00",
             "minutes": 60, "chunk_index": 0},
            {"task_id": "c", "date": "2026-12-01", "start": "08:00", "end": "09:30",
             "minutes": 90, "chunk_index": 0},
        ],
    }


# ------------------------------------------------------------------ 故意失败的用例

def over_merge_case():
    """两条不同任务（同课程、同题号、同截止，但标题不同）会被强行合并成一条。"""
    return {
        "case_id": "bad_over_merge",
        "observations": [
            {"source": "moodle", "source_id": "m-1", "course_key": "GEN0001",
             "course": "Generative AI", "semester": "2026W",
             "title": "Assignment 5: Sorting", "task_type": "assignment", "task_number": 5,
             "due_at": "2026-12-11T23:59:00", "due_date": "2026-12-11",
             "due_precision": "datetime", "confirmed_by": "official"},
            {"source": "gmail", "course_key": "GEN0001", "course": "Generative AI",
             "semester": "2026W", "title": "Assignment 5: Graphs", "task_type": "assignment",
             "task_number": 5, "due_date": "2026-12-11", "due_precision": "date",
             "confirmed_by": "professor"},
        ],
        "gold": {
            "clusters": [[0], [1]],
            "tasks": [
                {"id": "a", "course_key": "GEN0001", "task_type": "assignment",
                 "due_date": "2026-12-11"},
                {"id": "b", "course_key": "GEN0001", "task_type": "assignment",
                 "due_date": "2026-12-11"},
            ],
            "review_ids": [],
        },
    }


def missed_conflict_case():
    """gold 要求 C3_PAST_DUE 与一条待确认，但实际输入只会触发 C2。"""
    return {
        "case_id": "bad_missed_conflict",
        "now": "2026-12-01T13:00:00",
        "week_start": "2026-11-30",
        "tasks": [
            {"task_id": "t1", "title": "Midterm Quiz", "course_key": "GEN0001",
             "task_type": "quiz", "due_at": "2026-12-05T03:30:00", "priority": 4},
        ],
        "commitments": [],
        "config": {},
        "plan": None,
        "gold": {
            "rules": ["C2_IMPLAUSIBLE_TIME", "C3_PAST_DUE"],
            "dates": ["2026-12-05", "2026-11-01"],
            "affected": [["t1"], ["t1"]],
            "review_ids": ["t1"],
        },
    }


def knowledge_bias_case():
    """几乎全错的序列被要求达到 0.9 掌握度，必然超出容差。"""
    return {"case_id": "bad_knowledge_bias", "sequences": [[0.1, 0.0, 0.2, 0.1]],
            "expected_mastery": 0.9, "tolerance": 0.05}


def knowledge_calibration_case():
    """把能力排序写反：真实排序是 c < b < a，gold 却要求 a < b < c。"""
    case = copy.deepcopy(fixture_cases("knowledge.json")[3])
    case["case_id"] = "bad_knowledge_calibration"
    case["expected_theta_order"] = ["a", "b", "c"]
    return case


def scheduling_overload_case():
    """20 个 120 分钟任务只有 1680 分钟容量，gold 却要求全部排入。"""
    tasks = [
        {"task_id": f"x-{index:02d}", "title": f"Practice Set {index}",
         "course_key": "GEN0001", "task_type": "exercise", "duration_min": 120,
         "priority": 3, "due_date": "2026-12-04"}
        for index in range(20)
    ]
    return {"case_id": "bad_scheduling_overload", "week_start": "2026-11-30",
            "tasks": tasks, "commitments": [], "config": {},
            "gold": {"all_scheduled": True, "max_dropped": 0}}


# ------------------------------------------------------------------ 指标

class MetricsTests(unittest.TestCase):
    def test_prf_values(self):
        result = metrics.prf(3, 1, 2)
        self.assertEqual((result["tp"], result["fp"], result["fn"]), (3, 1, 2))
        self.assertEqual(result["precision"], 0.75)
        self.assertEqual(result["recall"], 0.6)
        self.assertEqual(result["f1"], 0.666667)

    def test_prf_zero_denominators_are_none(self):
        self.assertEqual(metrics.prf(0, 0, 0),
                         {"tp": 0, "fp": 0, "fn": 0,
                          "precision": None, "recall": None, "f1": None})
        false_only = metrics.prf(0, 2, 0)
        self.assertEqual((false_only["precision"], false_only["recall"], false_only["f1"]),
                         (0.0, None, 0.0))
        missed_only = metrics.prf(0, 0, 3)
        self.assertEqual((missed_only["precision"], missed_only["recall"], missed_only["f1"]),
                         (None, 0.0, 0.0))

    def test_prf_rejects_bad_counts(self):
        for bad in (-1, 1.5, True, "3", None):
            with self.subTest(value=bad):
                with self.assertRaises(ValueError):
                    metrics.prf(bad, 0, 0)

    def test_rate_and_empty_denominator(self):
        self.assertEqual(metrics.rate(1, 4), 0.25)
        self.assertEqual(metrics.rate(0, 4), 0.0)
        self.assertIsNone(metrics.rate(0, 0))
        with self.assertRaises(ValueError):
            metrics.rate(3, 2)

    def test_mae(self):
        self.assertEqual(metrics.mae([(0.9, 0.8), (0.7, 0.6)]), 0.1)
        self.assertEqual(metrics.mae([(0.9, 0.8)]), 0.1)
        self.assertIsNone(metrics.mae([]))
        with self.assertRaises(ValueError):
            metrics.mae([(float("nan"), 0.5)])
        with self.assertRaises(ValueError):
            metrics.mae([(0.5,)])

    def test_pairwise_clusters(self):
        result = metrics.pairwise_prf([[0, 1, 2], [3]], [[0, 1], [2, 3]])
        self.assertEqual((result["tp"], result["fp"], result["fn"]), (1, 1, 2))
        self.assertEqual(result["precision"], 0.5)
        self.assertEqual(result["recall"], 0.333333)
        self.assertEqual(result["f1"], 0.4)
        perfect = metrics.pairwise_prf([[0, 1, 2], [3]], [[2, 1, 0], [3]])
        self.assertEqual(perfect["f1"], 1.0)

    def test_pairwise_ignores_points_missing_from_one_side(self):
        result = metrics.pairwise_prf([[0, 1]], [[0, 1], [5, 6]])
        self.assertEqual(result["scored_points"], 2)
        self.assertEqual((result["tp"], result["fp"], result["fn"]), (1, 0, 0))
        self.assertEqual(result["precision"], 1.0)
        empty = metrics.pairwise_prf([], [])
        self.assertIsNone(empty["f1"])
        self.assertEqual(empty["scored_points"], 0)

    def test_pairwise_rejects_bad_clusters(self):
        with self.assertRaises(ValueError):
            metrics.pairwise_prf([[0, 0]], [])
        with self.assertRaises(ValueError):
            metrics.pairwise_prf([[True]], [])
        with self.assertRaises(ValueError):
            metrics.pairwise_prf("not-a-list", [])
        with self.assertRaises(ValueError):
            metrics.pairwise_prf([], [["x"]])
        with self.assertRaises(ValueError):
            # 同一个点不能同时属于两个簇，否则点对会重复计算。
            metrics.pairwise_prf([[0, 1], [1, 2]], [])

    def test_brier(self):
        self.assertEqual(metrics.brier([(0.8, True), (0.3, False)]), 0.065)
        self.assertEqual(metrics.brier([(1, 1), (0, 0)]), 0.0)
        self.assertIsNone(metrics.brier([]))
        with self.assertRaises(ValueError):
            metrics.brier([(1.2, True)])
        with self.assertRaises(ValueError):
            metrics.brier([(0.5, "yes")])


class ConstraintTests(unittest.TestCase):
    def test_clean_and_empty_plans_pass(self):
        self.assertEqual(metrics.constraint_violations(clean_plan(), scheduling_settings()), [])
        self.assertEqual(metrics.constraint_violations({"items": []}, scheduling_settings()), [])

    def test_overlap_is_reported(self):
        plan = clean_plan()
        plan["items"].append({"task_id": "d", "date": "2026-11-30", "start": "08:30",
                              "end": "08:45", "minutes": 15, "chunk_index": 0})
        violations = metrics.constraint_violations(plan, scheduling_settings())
        self.assertEqual([item["kind"] for item in violations], ["overlap"])
        violation = violations[0]
        self.assertEqual(violation["code"], "E_S_CONSTRAINT")
        self.assertEqual(sorted(violation["task_ids"]), ["a", "d"])
        self.assertIn("08:30", violation["detail"])

    def test_daily_cap_is_reported(self):
        plan = {"items": [
            {"task_id": "a", "date": "2026-11-30", "start": "07:00", "end": "09:00",
             "minutes": 120, "chunk_index": 0},
            {"task_id": "b", "date": "2026-11-30", "start": "09:00", "end": "11:00",
             "minutes": 120, "chunk_index": 0},
            {"task_id": "c", "date": "2026-11-30", "start": "11:00", "end": "12:00",
             "minutes": 60, "chunk_index": 0},
        ]}
        violations = metrics.constraint_violations(plan, scheduling_settings())
        self.assertEqual([item["kind"] for item in violations], ["daily_cap"])
        self.assertEqual(violations[0]["task_ids"], ["a", "b", "c"])
        self.assertIn("300", violations[0]["detail"])

    def test_outside_window_and_crossing_midnight(self):
        plan = {"items": [
            {"task_id": "early", "date": "2026-11-30", "start": "06:00", "end": "07:00",
             "minutes": 60, "chunk_index": 0},
            {"task_id": "late", "date": "2026-12-01", "start": "23:00", "end": "00:30",
             "minutes": 90, "chunk_index": 0},
        ]}
        violations = metrics.constraint_violations(plan, scheduling_settings())
        self.assertEqual([item["kind"] for item in violations],
                         ["outside_window", "outside_window"])
        self.assertEqual(sorted(item["task_ids"][0] for item in violations), ["early", "late"])

    def test_duplicate_chunk_index_is_reported(self):
        duplicate = {"items": [
            {"task_id": "a", "date": "2026-11-30", "start": "08:00", "end": "09:00",
             "minutes": 60, "chunk_index": 0},
            {"task_id": "a", "date": "2026-12-01", "start": "08:00", "end": "09:00",
             "minutes": 60, "chunk_index": 0},
        ]}
        violations = metrics.constraint_violations(duplicate, scheduling_settings())
        self.assertEqual([item["kind"] for item in violations], ["chunk_index"])
        distinct = copy.deepcopy(duplicate)
        distinct["items"][1]["chunk_index"] = 1
        self.assertEqual(metrics.constraint_violations(distinct, scheduling_settings()), [])

    def test_bad_plan_and_config_are_rejected(self):
        settings = scheduling_settings()
        with self.assertRaises(ValueError):
            metrics.constraint_violations(None, settings)
        with self.assertRaises(ValueError):
            metrics.constraint_violations({"items": {}}, settings)
        with self.assertRaises(ValueError):
            metrics.constraint_violations(
                {"items": [{"date": "2026-11-30", "start": "08:00", "minutes": 60}]}, settings)
        with self.assertRaises(ValueError):
            metrics.constraint_violations(
                {"items": [{"task_id": "a", "date": "2026-11-30", "start": "08:00",
                            "end": "08:00", "minutes": 0}]}, settings)
        with self.assertRaises(ValueError):
            metrics.constraint_violations(
                {"items": [{"task_id": "a", "date": "2026-11-30", "start": "08:00",
                            "end": "08:30", "minutes": 60}]}, settings)
        with self.assertRaises(ValueError):
            metrics.constraint_violations(clean_plan(), {"不认识的参数": 1})
        with self.assertRaises(ValueError):
            metrics.constraint_violations(clean_plan(), None)
        # 配置也接受 SchedulingConfig 实例（便于内部复用）。
        self.assertEqual(
            metrics.constraint_violations(clean_plan(), SchedulingConfig().to_dict()), [])


# ------------------------------------------------------------------ 误差分类

class TaxonomyTests(unittest.TestCase):
    #: spec 点名要求的排程/知识/管线码。
    REQUIRED_NEW_CODES = ("E_K_MASTERY_BIAS", "E_K_CALIBRATION", "E_S_DEADLINE_MISSED",
                          "E_S_OVERLOAD_DROPPED", "E_S_CONSTRAINT", "E_S_OBJECTIVE_GAP",
                          "E_P_PIPELINE_SHAPE")

    def test_covers_every_existing_runtime_code(self):
        for code in NORMALIZATION_CODES:
            self.assertIn(code, ERROR_TAXONOMY)
        for code in CONFLICT_RULES:
            self.assertIn(code, ERROR_TAXONOMY)
        self.assertEqual(ERROR_TAXONOMY["E_N_DUE_CONFLICT"]["label"],
                         NORMALIZATION_CODES["E_N_DUE_CONFLICT"])
        self.assertEqual(ERROR_TAXONOMY["C5_TIME_OVERLAP"]["label"],
                         CONFLICT_RULES["C5_TIME_OVERLAP"])

    def test_has_new_module_codes(self):
        for code in self.REQUIRED_NEW_CODES:
            with self.subTest(code=code):
                self.assertIn(code, ERROR_TAXONOMY)
        self.assertEqual(ERROR_TAXONOMY["E_K_MASTERY_BIAS"]["module"], "knowledge")
        self.assertEqual(ERROR_TAXONOMY["E_S_CONSTRAINT"]["module"], "scheduling")
        self.assertEqual(ERROR_TAXONOMY["E_P_PIPELINE_SHAPE"]["module"], "pipeline")

    def test_entries_have_valid_shape(self):
        for code, entry in ERROR_TAXONOMY.items():
            with self.subTest(code=code):
                self.assertEqual(sorted(entry),
                                 ["hint", "label", "module", "owner", "severity"])
                self.assertIn(entry["module"],
                              ("normalization", "conflicts", "knowledge",
                               "scheduling", "pipeline"))
                self.assertIn(entry["severity"], ("blocking", "warning", "info"))
                for field in ("label", "hint", "owner"):
                    self.assertIsInstance(entry[field], str)
                    self.assertTrue(entry[field].strip())

    def test_describe_error_known_and_unknown(self):
        entry = describe_error("E_S_CONSTRAINT")
        self.assertEqual(entry["code"], "E_S_CONSTRAINT")
        self.assertEqual({key: entry[key] for key in ERROR_TAXONOMY["E_S_CONSTRAINT"]},
                         ERROR_TAXONOMY["E_S_CONSTRAINT"])
        unknown = describe_error("E_TOTALLY_UNKNOWN")
        self.assertEqual(unknown["code"], "E_TOTALLY_UNKNOWN")
        self.assertEqual(unknown["module"], "pipeline")
        self.assertEqual(unknown["severity"], "warning")
        self.assertNotIn("E_TOTALLY_UNKNOWN", ERROR_TAXONOMY)
        # 未知码不抛错，非字符串也退化成通用条目。
        self.assertEqual(describe_error(None)["module"], "pipeline")
        self.assertIn("code", describe_error(None))

    def test_catalog_is_sorted_and_complete(self):
        rows = catalog()
        self.assertEqual([row["code"] for row in rows], sorted(ERROR_TAXONOMY))
        self.assertEqual(len(rows), len(ERROR_TAXONOMY))
        self.assertTrue(all(row["hint"] for row in rows))

    def test_every_emitted_error_code_is_registered(self):
        emitted = set()
        for result in (run_normalization([over_merge_case()]),
                       run_conflicts([missed_conflict_case()]),
                       run_knowledge([knowledge_bias_case(), knowledge_calibration_case()]),
                       run_scheduling([scheduling_overload_case()])):
            emitted.update(result["error_counts"])
        self.assertTrue(emitted)
        self.assertEqual(emitted - set(ERROR_TAXONOMY), set())


# ------------------------------------------------------------------ 四套基准

class SuiteRunnerTests(unittest.TestCase):
    def test_fixture_files_exist_and_parse(self):
        for name in ALL_FILES:
            with self.subTest(file=name):
                path = FIXTURES / name
                self.assertTrue(path.is_file())
                data = json.loads(path.read_text(encoding="utf-8"))
                self.assertEqual(data["version"], 1)
                self.assertTrue(data["cases"])

    def test_normalization_suite_passes(self):
        result = run_normalization(fixture_cases("normalization.json"))
        self.assertEqual(result["suite"], "normalization")
        self.assertEqual(result["case_count"], 4)
        self.assertEqual(result["passed"], 4)
        self.assertEqual(result["failed"], 0)
        self.assertEqual(result["errors"], [])
        self.assertEqual(result["metrics"]["clusters"]["f1"], 1.0)
        self.assertEqual(result["metrics"]["clusters"]["tp"], 5)
        self.assertEqual(result["metrics"]["review"]["tp"], 2)
        self.assertEqual(result["metrics"]["task_count_accuracy"], 1.0)
        for field in ("course_key", "task_type", "due_date"):
            self.assertEqual(result["metrics"]["field_accuracy"][field], 1.0)

    def test_conflicts_suite_passes(self):
        result = run_conflicts(fixture_cases("conflicts.json"))
        self.assertEqual(result["case_count"], 5)
        self.assertEqual(result["passed"], 5)
        self.assertEqual(result["errors"], [])
        self.assertEqual(result["metrics"]["conflicts"]["tp"], 10)
        self.assertEqual(result["metrics"]["conflicts"]["fp"], 0)
        self.assertEqual(result["metrics"]["conflicts"]["fn"], 0)
        self.assertEqual(result["metrics"]["rule_hits"],
                         {"hit": 9, "total": 9, "rate": 1.0})
        self.assertEqual(result["metrics"]["needs_review"]["tp"], 1)

    def test_knowledge_suite_passes(self):
        result = run_knowledge(fixture_cases("knowledge.json"))
        self.assertEqual(result["case_count"], 4)
        self.assertEqual(result["passed"], 4)
        self.assertEqual(result["metrics"]["bkt_within_tolerance"], 1.0)
        self.assertEqual(result["metrics"]["rasch_order_accuracy"], 1.0)
        self.assertLess(result["metrics"]["bkt_mae"], 0.1)

    def test_scheduling_suite_uses_heuristic_without_ortools(self):
        result = run_scheduling(fixture_cases("scheduling.json"))
        self.assertEqual(result["case_count"], 3)
        self.assertEqual(result["passed"], 3)
        self.assertEqual(result["metrics"]["constraint_violations"]["total"], 0)
        self.assertEqual(result["metrics"]["on_time"]["rate"], 0.875)
        self.assertEqual(result["metrics"]["dropped"]["total"], 8)
        for case in result["cases"]:
            self.assertEqual(case["metrics"]["solver"], "heuristic")
            self.assertEqual(case["metrics"]["constraint_violations"], 0)
            self.assertIn("on_time_rate", case["metrics"])
            self.assertIn("objective", case["metrics"])

    def test_empty_cases_return_none_rates(self):
        for runner in (run_normalization, run_conflicts, run_knowledge, run_scheduling):
            with self.subTest(suite=runner.__name__):
                result = runner([])
                self.assertEqual(result["case_count"], 0)
                self.assertEqual(result["passed"], 0)
                self.assertEqual(result["failed"], 0)
                self.assertEqual(result["errors"], [])
                self.assertEqual(result["error_counts"], {})
                self.assertEqual(result["cases"], [])
                self.assertIsNone(result["metrics"]["exact_case_rate"])

    def test_duplicate_case_ids_are_rejected(self):
        case = fixture_cases("normalization.json")[0]
        with self.assertRaises(ValueError):
            run_normalization([case, copy.deepcopy(case)])

    def test_unknown_case_field_is_rejected(self):
        for runner, name in ((run_normalization, "normalization.json"),
                             (run_conflicts, "conflicts.json"),
                             (run_knowledge, "knowledge.json"),
                             (run_scheduling, "scheduling.json")):
            with self.subTest(suite=name):
                case = fixture_cases(name)[0]
                case["unexpected_field"] = True
                with self.assertRaises(ValueError):
                    runner([case])

    def test_malformed_gold_is_rejected(self):
        case = fixture_cases("normalization.json")[0]
        leaky = copy.deepcopy(case)
        leaky["gold"]["clusters"] = [[0, 1, 2]]  # 漏掉观测 3
        with self.assertRaises(ValueError):
            run_normalization([leaky])
        dangling = copy.deepcopy(case)
        dangling["gold"]["review_ids"] = ["missing-task"]
        with self.assertRaises(ValueError):
            run_normalization([dangling])
        conflict = fixture_cases("conflicts.json")[1]
        broken = copy.deepcopy(conflict)
        broken["gold"]["affected"] = broken["gold"]["affected"][:1]
        with self.assertRaises(ValueError):
            run_conflicts([broken])

    def test_knowledge_case_needs_exactly_one_payload(self):
        case = fixture_cases("knowledge.json")[0]
        case["responses"] = []
        with self.assertRaises(ValueError):
            run_knowledge([case])
        with self.assertRaises(ValueError):
            run_knowledge([{"case_id": "empty_case"}])
        bad_sequence = {"case_id": "bad_sequence", "sequences": [[1.5, 0.5]],
                        "expected_mastery": 0.5, "tolerance": 0.2}
        with self.assertRaises(ValueError):
            run_knowledge([bad_sequence])

    def test_bad_plan_dict_is_rejected(self):
        case = fixture_cases("conflicts.json")[2]  # 带 plan 的用例
        wrong_day = copy.deepcopy(case)
        wrong_day["plan"]["items"][0]["date"] = "2026-12-01"  # day=0 却是周二
        with self.assertRaises(ValueError):
            run_conflicts([wrong_day])
        zero_minutes = copy.deepcopy(case)
        zero_minutes["plan"]["items"][0]["minutes"] = 0
        with self.assertRaises(ValueError):
            run_conflicts([zero_minutes])

    def test_scheduling_gold_is_validated(self):
        case = fixture_cases("scheduling.json")[0]
        negative = copy.deepcopy(case)
        negative["gold"]["max_dropped"] = -1
        with self.assertRaises(ValueError):
            run_scheduling([negative])
        unknown = copy.deepcopy(case)
        unknown["gold"]["unknown_bound"] = 1
        with self.assertRaises(ValueError):
            run_scheduling([unknown])


class IntentionalFailureTests(unittest.TestCase):
    def test_over_merge_is_reported(self):
        result = run_normalization([over_merge_case()])
        self.assertEqual(result["case_count"], 1)
        self.assertEqual(result["passed"], 0)
        self.assertLess(result["passed"], result["case_count"])
        self.assertIn("E_N_OVER_MERGE", result["error_counts"])
        self.assertTrue(any(code.startswith("E_N_") for code in result["error_counts"]))
        self.assertGreater(result["cases"][0]["metrics"]["clusters"]["fp"], 0)
        self.assertFalse(result["cases"][0]["passed"])

    def test_missed_conflict_is_reported(self):
        result = run_conflicts([missed_conflict_case()])
        self.assertEqual(result["passed"], 0)
        self.assertIn("E_C_MISSED_CONFLICT", result["error_counts"])
        self.assertIn("E_C_REVIEW_MISS", result["error_counts"])
        self.assertEqual(result["cases"][0]["metrics"]["conflicts"]["fn"], 1)

    def test_knowledge_bias_is_reported(self):
        biased = run_knowledge([knowledge_bias_case()])
        self.assertEqual(biased["passed"], 0)
        self.assertIn("E_K_MASTERY_BIAS", biased["error_counts"])
        self.assertLess(biased["metrics"]["bkt_within_tolerance"], 1.0)
        calibrated = run_knowledge([knowledge_calibration_case()])
        self.assertEqual(calibrated["passed"], 0)
        self.assertIn("E_K_CALIBRATION", calibrated["error_counts"])
        self.assertFalse(calibrated["cases"][0]["metrics"]["order_ok"])

    def test_scheduling_overload_is_reported(self):
        result = run_scheduling([scheduling_overload_case()])
        self.assertEqual(result["passed"], 0)
        self.assertIn("E_S_OVERLOAD_DROPPED", result["error_counts"])
        case_metrics = result["cases"][0]["metrics"]
        self.assertGreater(case_metrics["dropped_tasks"], 0)
        # 排程本身不违反硬约束，只是排不下：两类问题要分开报告。
        self.assertEqual(case_metrics["constraint_violations"], 0)


# ------------------------------------------------------------------ 报告

class ReportTests(unittest.TestCase):
    def test_report_structure_and_totals(self):
        report = run_all()
        self.assertEqual(sorted(report),
                         ["generated_at", "suites", "taxonomy_version", "totals", "version"])
        self.assertEqual(report["version"], 1)
        self.assertEqual(report["taxonomy_version"], TAXONOMY_VERSION)
        datetime.fromisoformat(report["generated_at"])
        self.assertEqual([suite["suite"] for suite in report["suites"]], list(SUITE_NAMES))

        for suite in report["suites"]:
            with self.subTest(suite=suite["suite"]):
                self.assertEqual(sorted(suite),
                                 ["case_count", "cases", "error_counts", "errors",
                                  "failed", "metrics", "passed", "suite"])
                self.assertEqual(suite["case_count"], len(suite["cases"]))
                self.assertEqual(suite["case_count"], suite["passed"] + suite["failed"])
                self.assertEqual(sum(suite["error_counts"].values()), len(suite["errors"]))
                self.assertEqual(suite["errors"], [])
                self.assertEqual(suite["error_counts"], {})
                self.assertEqual(suite["metrics"]["exact_case_rate"], 1.0)
                for case in suite["cases"]:
                    self.assertIn("case_id", case)
                    self.assertIn("passed", case)

        totals = report["totals"]
        self.assertEqual(sorted(totals), ["cases", "error_counts", "errors", "failed", "passed"])
        self.assertEqual(totals["cases"], 16)
        self.assertEqual(totals["cases"], sum(suite["case_count"] for suite in report["suites"]))
        self.assertEqual(totals["passed"], totals["cases"])
        self.assertEqual(totals["failed"], 0)
        self.assertEqual(totals["errors"], 0)
        self.assertEqual(totals["error_counts"], {})
        # 报告要能直接 json.dump 出去（不写盘由调用方决定）。
        json.dumps(report, ensure_ascii=False)

    def test_failures_are_aggregated_in_totals(self):
        dataset = read_dataset("normalization.json")
        dataset["cases"] = [over_merge_case()] + dataset["cases"]
        with serve_text({"normalization.json": json.dumps(dataset, ensure_ascii=False)}):
            report = run_all()
        totals = report["totals"]
        self.assertEqual(totals["cases"], 17)
        self.assertEqual(totals["failed"], 1)
        self.assertEqual(totals["passed"], totals["cases"] - 1)
        self.assertGreater(totals["errors"], 0)
        self.assertIn("E_N_OVER_MERGE", totals["error_counts"])
        self.assertEqual(sum(totals["error_counts"].values()), totals["errors"])
        normalization = report["suites"][0]
        self.assertEqual(normalization["failed"], 1)
        self.assertFalse(normalization["cases"][0]["passed"])

    def test_report_is_deterministic(self):
        first = run_all()
        second = run_all()
        self.assertEqual(first["suites"], second["suites"])
        self.assertEqual(first["totals"], second["totals"])

    def test_missing_scheduling_is_skipped(self):
        with hide_files("scheduling.json"):
            report = run_all()
        self.assertEqual([suite["suite"] for suite in report["suites"]], list(SUITE_NAMES))
        skipped = report["suites"][3]
        self.assertEqual(skipped["case_count"], 0)
        self.assertIn("scheduling.json", skipped["skipped"])
        self.assertNotIn("skipped", report["suites"][0])
        self.assertEqual(report["totals"]["cases"], 13)

    def test_bad_json_is_rejected(self):
        with serve_text({"normalization.json": "{这不是 JSON"}):
            with self.assertRaises(ValueError) as caught:
                run_all()
        self.assertIn("normalization.json", str(caught.exception))

    def test_unknown_dataset_field_is_rejected(self):
        data = read_dataset("normalization.json")
        data["unknown_top_level"] = 1
        with serve_text({"normalization.json": json.dumps(data, ensure_ascii=False)}):
            with self.assertRaises(ValueError):
                run_all()

    def test_missing_required_file_is_rejected(self):
        with hide_files("normalization.json"):
            with self.assertRaises(ValueError) as caught:
                run_all()
        self.assertIn("normalization.json", str(caught.exception))

    def test_missing_directory_and_bad_dir_argument(self):
        with self.assertRaises(ValueError):
            run_all(FIXTURES / "no-such-dir")
        with self.assertRaises(ValueError):
            run_all(123)

    def test_validate_dataset_in_memory(self):
        self.assertEqual(harness.validate_dataset(
            {"version": 1, "dataset_id": "x", "cases": []}, "x.json")["version"], 1)
        for broken in (None, [], {"cases": []}, {"version": 2, "cases": []},
                       {"version": 1, "cases": "nope"},
                       {"version": 1, "cases": [], "extra": 1},
                       {"version": 1, "cases": [], "synthetic": "yes"}):
            with self.subTest(value=broken):
                with self.assertRaises(ValueError):
                    harness.validate_dataset(broken, "x.json")

    def test_empty_fixtures_produce_zero_totals(self):
        empty = json.dumps({"version": 1, "dataset_id": "empty", "cases": []})
        overlay = {name: empty for name in REQUIRED_FILES}
        with serve_text(overlay), hide_files("scheduling.json"):
            report = run_all()
        self.assertEqual(report["totals"],
                         {"cases": 0, "passed": 0, "failed": 0, "errors": 0,
                          "error_counts": {}})
        self.assertIsNone(report["suites"][0]["metrics"]["exact_case_rate"])
        self.assertIn("skipped", report["suites"][3])

    def test_run_all_does_not_write_files(self):
        with patch.object(Path, "write_text", side_effect=AssertionError("评测不写文件")), \
                patch.object(Path, "write_bytes", side_effect=AssertionError("评测不写文件")), \
                patch.object(Path, "mkdir", side_effect=AssertionError("评测不写文件")):
            report = run_all()
        self.assertEqual(report["totals"]["failed"], 0)

    def test_default_fixtures_dir_points_at_read_fixtures(self):
        directory = harness.default_fixtures_dir()
        self.assertEqual(directory.resolve(), FIXTURES.resolve())


if __name__ == "__main__":
    unittest.main()
