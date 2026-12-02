"""planner_core.knowledge 的离线单元测试：BKT、Rasch、掌握画像、复习预算。

只依赖标准库，不联网；按仓库习惯把 ``src`` 插进 ``sys.path`` 并关闭字节码写入，
可以直接用 ``python -I -B tests/test_planner_core_knowledge.py`` 运行。
"""

import math
import sys
import unittest
from datetime import datetime, timezone
from pathlib import Path

sys.dont_write_bytecode = True
PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT / "src"))

from planner_core.core.config import KnowledgeConfig
from planner_core.core.model import ReviewAllocation
from planner_core.knowledge import (
    BKTModel,
    KnowledgeEvent,
    RaschModel,
    build_profile,
    review_plan,
)

#: 固定「现在」：柏林时间 2026-12-01 13:00（UTC 正午），保证测试可复现。
NOW = datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc)
GENERATED_AT = "2026-12-01T13:00:00"

#: 学得快：连续答对；学得慢：时对时错，说明还没有稳定掌握。
FAST_SEQUENCE = [1.0] * 8
SLOW_SEQUENCE = [1.0, 0.0, 1.0, 0.0, 1.0, 0.0, 1.0, 0.0]
BKT_KEYS = {"p_l0", "p_transit", "p_slip", "p_guess", "log_likelihood", "iterations"}

#: Rasch 合成数据的真实参数：30 个学习者、20 个题目。
LEARNER_COUNT = 30
ITEM_COUNT = 20
TRUE_THETA = {f"L{index:02d}": -1.5 + 3.0 * index / (LEARNER_COUNT - 1)
              for index in range(LEARNER_COUNT)}
TRUE_DIFFICULTY = {f"I{index:02d}": -1.2 + 2.4 * index / (ITEM_COUNT - 1)
                   for index in range(ITEM_COUNT)}


# ------------------------------------------------------------------ 工具

def pearson(first, second):
    """皮尔逊相关系数（样本非空、方差非零）。"""
    if len(first) != len(second) or not first:
        raise ValueError("两组数据必须等长且非空。")
    size = len(first)
    mean_first = sum(first) / size
    mean_second = sum(second) / size
    numerator = sum((left - mean_first) * (right - mean_second)
                    for left, right in zip(first, second))
    left_norm = math.sqrt(sum((left - mean_first) ** 2 for left in first))
    right_norm = math.sqrt(sum((right - mean_second) ** 2 for right in second))
    return numerator / (left_norm * right_norm)


def fraction(value):
    """取小数部分（0 <= x < 1）。"""
    return value - math.floor(value)


def synthetic_responses():
    """按固定公式生成作答矩阵。

    概率由已知的 θ、b 算出，再用二维低差异（Kronecker）序列取分位点：
    ``u = frac((i+1)·φ + (j+1)·(√2−1) + 0.5)``，``u < P(答对)`` 记为答对。
    整个生成过程是确定性的，不使用随机数，同一份数据每次完全一致。
    """
    golden = (math.sqrt(5.0) - 1.0) / 2.0
    silver = math.sqrt(2.0) - 1.0
    rows = []
    for learner_index, (learner, theta) in enumerate(TRUE_THETA.items()):
        for item_index, (item, difficulty) in enumerate(TRUE_DIFFICULTY.items()):
            probability = 1.0 / (1.0 + math.exp(-(theta - difficulty)))
            quantile = fraction((learner_index + 1) * golden
                                + (item_index + 1) * silver + 0.5)
            rows.append({"learner": learner, "item": item,
                         "correct": 1.0 if quantile < probability else 0.0})
    return rows


# ------------------------------------------------------------------ BKT

class BKTModelTest(unittest.TestCase):
    """标准 BKT：EM 拟合、后验、掌握度、序列化。"""

    def test_discriminates_fast_and_slow_learners(self):
        model = BKTModel()
        model.fit([FAST_SEQUENCE, SLOW_SEQUENCE])
        fast = model.mastery(FAST_SEQUENCE)
        slow = model.mastery(SLOW_SEQUENCE)
        self.assertGreaterEqual(fast, 0.0)
        self.assertLessEqual(fast, 1.0)
        self.assertGreaterEqual(slow, 0.0)
        self.assertLessEqual(slow, 1.0)
        self.assertGreater(fast - slow, 0.2,
                           "连续答对的学习者掌握度应明显高于时对时错的学习者")

    def test_posterior_length_range_and_monotonicity(self):
        model = BKTModel(KnowledgeConfig())
        rising = model.posterior([1.0] * 6)
        self.assertEqual(len(rising), 6)
        self.assertTrue(all(0.0 <= value <= 1.0 for value in rising))
        self.assertTrue(all(later >= earlier - 1e-12
                            for earlier, later in zip(rising, rising[1:])))
        falling = model.posterior([0.0] * 6)
        self.assertEqual(len(falling), 6)
        self.assertTrue(all(later <= earlier + 1e-12
                            for earlier, later in zip(falling, falling[1:])))
        self.assertEqual(model.posterior([]), [])
        self.assertAlmostEqual(model.mastery([]), KnowledgeConfig().p_l0)
        self.assertTrue(0.0 <= model.uncertainty([]) <= 1.0)

    def test_em_parameters_are_bounded_and_reproducible(self):
        config = KnowledgeConfig()
        first = BKTModel(config).fit([FAST_SEQUENCE, SLOW_SEQUENCE])
        second = BKTModel(config).fit([FAST_SEQUENCE, SLOW_SEQUENCE])
        self.assertEqual(first, second, "同样输入必须得到完全相同的拟合结果")
        self.assertEqual(set(first), BKT_KEYS)
        for name in ("p_l0", "p_transit", "p_slip", "p_guess"):
            self.assertGreaterEqual(first[name], config.param_floor)
            self.assertLessEqual(first[name], config.param_ceiling)
        self.assertTrue(math.isfinite(first["log_likelihood"]))
        self.assertLessEqual(first["log_likelihood"], 0.0)
        self.assertGreaterEqual(first["iterations"], 1)

    def test_soft_observations_and_zero_weight(self):
        model = BKTModel()
        result = model.fit([[0.9, 0.4, 0.7]], weights=[[1.0, 0.5, 0.0]])
        self.assertEqual(set(result), BKT_KEYS)
        posterior = model.posterior([0.9, 0.4, 0.7], [1.0, 0.5, 0.0])
        self.assertEqual(len(posterior), 3)
        self.assertTrue(all(0.0 <= value <= 1.0 for value in posterior))

        config = KnowledgeConfig()
        skipped = BKTModel(config).fit([[]], weights=[[]])
        self.assertEqual(skipped["iterations"], 0)
        self.assertEqual(skipped["log_likelihood"], 0.0)
        self.assertAlmostEqual(skipped["p_l0"], config.p_l0)
        zero = BKTModel(config).fit([[0.5]], weights=[[0.0]])
        self.assertEqual(zero["iterations"], 0)

    def test_log_likelihood_is_monotonic_in_em_iterations(self):
        few = BKTModel(KnowledgeConfig(em_iterations=1)).fit([FAST_SEQUENCE, SLOW_SEQUENCE])
        many = BKTModel(KnowledgeConfig(em_iterations=60)).fit([FAST_SEQUENCE, SLOW_SEQUENCE])
        self.assertGreaterEqual(many["log_likelihood"], few["log_likelihood"] - 1e-9)

    def test_serialisation_round_trip(self):
        model = BKTModel()
        model.fit([FAST_SEQUENCE, SLOW_SEQUENCE])
        restored = BKTModel.from_dict(model.to_dict())
        self.assertEqual(restored.to_dict(), model.to_dict())
        self.assertAlmostEqual(restored.mastery(FAST_SEQUENCE), model.mastery(FAST_SEQUENCE))

    def test_invalid_inputs(self):
        with self.assertRaises(ValueError):
            BKTModel(config="config")
        with self.assertRaises(ValueError):
            BKTModel().fit("not-a-list")
        with self.assertRaises(ValueError):
            BKTModel().fit([[0.5], "row"])
        with self.assertRaises(ValueError):
            BKTModel().fit([[0.5, 1.5]])
        with self.assertRaises(ValueError):
            BKTModel().fit([[0.5]], weights=[[1.0, 0.5]])
        with self.assertRaises(ValueError):
            BKTModel().fit([[0.5]], weights=[[1.5]])
        with self.assertRaises(ValueError):
            BKTModel().posterior("sequence")
        with self.assertRaises(ValueError):
            BKTModel().posterior([0.5], weight=[1.0, 0.5])
        with self.assertRaises(ValueError):
            BKTModel.from_dict("not-a-dict")


# ------------------------------------------------------------------ Rasch

class RaschModelTest(unittest.TestCase):
    """简化 Rasch：合成数据恢复、确定性、序列化。"""

    def setUp(self):
        self.responses = synthetic_responses()
        self.model = RaschModel()
        self.result = self.model.fit(self.responses)

    def test_recovers_known_abilities_and_difficulties(self):
        abilities = [self.model.ability(learner) for learner in TRUE_THETA]
        difficulties = [self.model.difficulty(item) for item in TRUE_DIFFICULTY]
        self.assertEqual(set(self.result), {"theta", "difficulty", "iterations"})
        self.assertGreater(pearson(abilities, list(TRUE_THETA.values())), 0.9)
        self.assertGreater(pearson(difficulties, list(TRUE_DIFFICULTY.values())), 0.9)
        self.assertAlmostEqual(sum(difficulties) / len(difficulties), 0.0, places=6)

    def test_predictions_and_defaults(self):
        probability = self.model.probability("L00", "I00")
        self.assertGreater(probability, 0.0)
        self.assertLess(probability, 1.0)
        self.assertAlmostEqual(self.model.ability("L00") - self.model.difficulty("I00"),
                               math.log(probability / (1.0 - probability)))
        self.assertEqual(self.model.ability("不存在"), 0.0)
        self.assertEqual(self.model.difficulty("不存在"), 0.0)
        self.assertAlmostEqual(self.model.probability("不存在", "不存在"), 0.5)

    def test_fit_is_deterministic_and_round_trips(self):
        again = RaschModel().fit(self.responses)
        self.assertEqual(again, self.result)
        restored = RaschModel.from_dict(self.model.to_dict())
        self.assertEqual(restored.to_dict(), self.model.to_dict())
        self.assertAlmostEqual(restored.ability("L00"), self.model.ability("L00"))

    def test_empty_input_and_iterations(self):
        model = RaschModel()
        self.assertEqual(model.fit([]), {"theta": {}, "difficulty": {}, "iterations": 0})
        limited = RaschModel().fit(self.responses, iterations=5)
        self.assertEqual(limited["iterations"], 5)
        with self.assertRaises(ValueError):
            RaschModel().fit(self.responses, iterations=0)

    def test_invalid_inputs(self):
        with self.assertRaises(ValueError):
            RaschModel(config="config")
        with self.assertRaises(ValueError):
            RaschModel().fit("responses")
        with self.assertRaises(ValueError):
            RaschModel().fit([{"item": "i", "correct": 1.0}])
        with self.assertRaises(ValueError):
            RaschModel().fit([{"learner": "l", "correct": 1.0}])
        with self.assertRaises(ValueError):
            RaschModel().fit([{"learner": "l", "item": "i"}])
        with self.assertRaises(ValueError):
            RaschModel().fit([{"learner": "l", "item": "i", "correct": "yes"}])
        with self.assertRaises(ValueError):
            RaschModel().fit([{"learner": "l", "item": "i", "correct": 1.0, "weight": 1.5}])
        with self.assertRaises(ValueError):
            RaschModel().ability("")


# ------------------------------------------------------------------ 画像

PROFILE_EVENTS = [
    KnowledgeEvent(course_key="fop", topic="loop", kind="quiz", value=0.9,
                   at="2026-11-20T10:00:00"),
    KnowledgeEvent(course_key="fop", topic="loop", kind="understanding", value="hard",
                   at="2026-11-21T10:00:00"),
    KnowledgeEvent(course_key="fop", topic="array", kind="quiz", value=0.4,
                   at="2026-11-22T10:00:00"),
    KnowledgeEvent(course_key="db", topic="sql", kind="task", value=0.7,
                   at="2026-11-23T10:00:00"),
    {"course_key": "db", "topic": "sql", "kind": "quiz", "value": 0.8,
     "at": "2026-11-24T10:00:00"},
]


class BuildProfileTest(unittest.TestCase):
    """画像：分组、统计、证据不足、非法输入、确定性。"""

    def setUp(self):
        self.config = KnowledgeConfig()
        self.profile = build_profile(PROFILE_EVENTS, courses={"fop": "编程基础"},
                                     config=self.config, now=NOW)
        self.courses = {course["course_key"]: course for course in self.profile["courses"]}

    def test_shape_and_grouping(self):
        self.assertEqual(self.profile["version"], 1)
        self.assertEqual(self.profile["generated_at"], GENERATED_AT)
        self.assertEqual([course["course_key"] for course in self.profile["courses"]],
                         ["db", "fop"])
        self.assertNotIn("course", self.courses["db"])
        self.assertEqual(self.courses["fop"]["course"], "编程基础")

        fop_topics = {topic["topic"]: topic for topic in self.courses["fop"]["topics"]}
        self.assertEqual(set(fop_topics), {"loop", "array"})
        self.assertEqual(fop_topics["loop"]["events"], 2)
        self.assertEqual(fop_topics["loop"]["evidence_count"], 2)
        self.assertEqual(fop_topics["loop"]["last_practiced_at"], "2026-11-21T10:00:00")
        self.assertEqual(fop_topics["array"]["events"], 1)
        self.assertEqual(self.courses["fop"]["evidence_count"], 3)

        sql = self.courses["db"]["topics"][0]
        self.assertEqual(sql["topic"], "sql")
        self.assertEqual(sql["events"], 2)
        self.assertEqual(sql["last_practiced_at"], "2026-11-24T10:00:00")
        self.assertEqual(len(sql["topic_id"]), 16)

    def test_topics_sorted_by_mastery_and_values_bounded(self):
        for course in self.profile["courses"]:
            masteries = [topic["mastery"] for topic in course["topics"]]
            self.assertEqual(masteries, sorted(masteries))
            self.assertGreaterEqual(course["mastery"], 0.0)
            self.assertLessEqual(course["mastery"], 1.0)
            for topic in course["topics"]:
                self.assertGreaterEqual(topic["mastery"], 0.0)
                self.assertLessEqual(topic["mastery"], 1.0)
                self.assertGreaterEqual(topic["uncertainty"], 0.0)
                self.assertLessEqual(topic["uncertainty"], 1.0)
                self.assertEqual(set(topic["params"]),
                                 {"p_l0", "p_transit", "p_slip", "p_guess",
                                  "log_likelihood", "iterations"})
                for name in ("p_l0", "p_transit", "p_slip", "p_guess"):
                    self.assertGreaterEqual(topic["params"][name], self.config.param_floor)
                    self.assertLessEqual(topic["params"][name], self.config.param_ceiling)

    def test_summary(self):
        summary = self.profile["summary"]
        self.assertAlmostEqual(summary["coverage"], 1.0)
        self.assertEqual(len(summary["weakest"]), 3)
        self.assertEqual(len(summary["strongest"]), 3)
        self.assertLessEqual(summary["weakest"][0]["mastery"],
                             summary["weakest"][-1]["mastery"])
        self.assertGreaterEqual(summary["strongest"][0]["mastery"],
                                summary["strongest"][-1]["mastery"])

    def test_missing_evidence_uses_prior(self):
        profile = build_profile(
            [KnowledgeEvent(course_key="c", topic="t", kind="quiz", value=0.9,
                            weight=0.0, at="2026-11-01T10:00:00")],
            config=self.config, now=NOW)
        topic = profile["courses"][0]["topics"][0]
        self.assertEqual(topic["events"], 1)
        self.assertEqual(topic["evidence_count"], 0)
        self.assertAlmostEqual(topic["mastery"], self.config.p_l0)
        self.assertEqual(topic["uncertainty"], 1.0)
        self.assertEqual(profile["summary"]["coverage"], 0.0)

    def test_empty_events(self):
        profile = build_profile([], now=NOW)
        self.assertEqual(profile["courses"], [])
        self.assertEqual(profile["summary"]["coverage"], 0.0)
        self.assertEqual(profile["summary"]["weakest"], [])
        self.assertEqual(profile["summary"]["strongest"], [])
        self.assertEqual(profile["generated_at"], GENERATED_AT)

    def test_understanding_and_missing_timestamp(self):
        profile = build_profile([
            KnowledgeEvent(course_key="c", topic="t", kind="understanding", value="understood"),
            KnowledgeEvent(course_key="c", topic="t", kind="understanding", value=0.5,
                           at="2026-11-30T10:00:00"),
        ], now=NOW)
        topic = profile["courses"][0]["topics"][0]
        self.assertEqual(topic["events"], 2)
        self.assertEqual(topic["last_practiced_at"], GENERATED_AT)
        self.assertGreaterEqual(topic["params"]["iterations"], 0)

    def test_profile_is_deterministic(self):
        again = build_profile(PROFILE_EVENTS, courses={"fop": "编程基础"},
                              config=self.config, now=NOW)
        self.assertEqual(again, self.profile)

    def test_invalid_inputs(self):
        with self.assertRaises(ValueError):
            KnowledgeEvent(course_key="", topic="t", kind="quiz", value=0.5)
        with self.assertRaises(ValueError):
            KnowledgeEvent(course_key="c", topic="  ", kind="quiz", value=0.5)
        with self.assertRaises(ValueError):
            KnowledgeEvent(course_key="c", topic="t", kind="unknown", value=0.5)
        with self.assertRaises(ValueError):
            KnowledgeEvent(course_key="c", topic="t", kind="quiz", value=1.5)
        with self.assertRaises(ValueError):
            KnowledgeEvent(course_key="c", topic="t", kind="understanding", value="maybe")
        with self.assertRaises(ValueError):
            KnowledgeEvent(course_key="c", topic="t", kind="quiz", value=0.5, weight=2.0)
        with self.assertRaises(ValueError):
            KnowledgeEvent(course_key="c", topic="t", kind="quiz", value=0.5,
                           at="not-a-time")
        with self.assertRaises(ValueError):
            build_profile(None, now=NOW)
        with self.assertRaises(ValueError):
            build_profile(["event-as-text"], now=NOW)
        with self.assertRaises(ValueError):
            build_profile([{"course_key": "c", "topic": "t", "kind": "quiz",
                            "value": 0.5, "unknown": 1}], now=NOW)
        with self.assertRaises(ValueError):
            build_profile([{"course_key": "c", "kind": "quiz", "value": 0.5}], now=NOW)
        with self.assertRaises(ValueError):
            build_profile([], courses=["fop"], now=NOW)
        with self.assertRaises(ValueError):
            build_profile([], config="config", now=NOW)


# ------------------------------------------------------------------ 复习预算

def make_profile(topics_by_course):
    """构造 review_plan 需要的最小画像结构。"""
    courses = []
    for course_key, topics in topics_by_course.items():
        courses.append({
            "course_key": course_key,
            "mastery": 0.5,
            "uncertainty": 0.5,
            "evidence_count": sum(topic.get("evidence_count", 1) for topic in topics),
            "topics": [{"topic": topic["topic"], "mastery": topic["mastery"],
                        "uncertainty": topic.get("uncertainty", 0.5),
                        "evidence_count": topic.get("evidence_count", 1),
                        "last_practiced_at": topic.get("last_practiced_at",
                                                       "2026-11-10T10:00:00")}
                       for topic in topics],
        })
    return {"version": 1, "generated_at": GENERATED_AT, "courses": courses,
            "summary": {"weakest": [], "strongest": [], "coverage": 1.0}}


class ReviewPlanTest(unittest.TestCase):
    """复习预算：总量、块大小、优先级、上限、非法输入。"""

    def setUp(self):
        self.config = KnowledgeConfig()
        self.profile = make_profile({
            "c1": [
                {"topic": "weak", "mastery": 0.2},
                {"topic": "mid", "mastery": 0.6},
                {"topic": "strong", "mastery": 0.95},
            ],
            "c2": [{"topic": "x", "mastery": 0.5}],
        })
        self.plan = review_plan(self.profile, exam_weights={"c1": 1.0, "c2": 0.2},
                                budget_minutes=180, config=self.config, now=NOW)

    def test_returns_allocations_within_budget_and_block_bounds(self):
        self.assertTrue(self.plan)
        self.assertTrue(all(isinstance(item, ReviewAllocation) for item in self.plan))
        self.assertLessEqual(sum(item.minutes for item in self.plan), 180)
        for item in self.plan:
            self.assertGreaterEqual(item.minutes, self.config.min_block_minutes)
            self.assertLessEqual(item.minutes, self.config.max_block_minutes)
            self.assertEqual(item.minutes % 5, 0)
            self.assertIn(item.priority, (1, 2, 3, 4, 5))
            self.assertEqual(item.course_key in {"c1", "c2"}, True)

    def test_weaker_topic_gets_more_and_first_priority(self):
        self.assertEqual(self.plan[0].title, "weak")
        self.assertEqual(self.plan[0].priority, 1)
        self.assertGreater(self.plan[0].minutes, self.plan[-1].minutes)
        self.assertGreaterEqual(self.plan[0].minutes, self.plan[1].minutes)

    def test_exam_weight_and_reason(self):
        weights = {item.title: item.exam_weight for item in self.plan}
        self.assertEqual(weights["weak"], 1.0)
        self.assertEqual(weights["x"], 0.2)
        for item in self.plan:
            self.assertIn("Mastery", item.reason)
            self.assertIn(" min", item.reason)

    def test_budget_allows_at_most_eight_topics(self):
        many = make_profile({"c": [
            {"topic": f"t{index}", "mastery": 0.05 + 0.09 * index}
            for index in range(10)
        ]})
        plan = review_plan(many, budget_minutes=900, config=self.config, now=NOW)
        self.assertLessEqual(len(plan), 8)
        self.assertLessEqual(sum(item.minutes for item in plan), 900)
        self.assertTrue(all(item.minutes % 5 == 0 for item in plan))

    def test_small_budget_skips_topics_that_cannot_fit(self):
        plan = review_plan(self.profile, budget_minutes=10, config=self.config, now=NOW)
        self.assertEqual(plan, [])
        tight = review_plan(self.profile, budget_minutes=100, config=self.config, now=NOW)
        self.assertLessEqual(sum(item.minutes for item in tight), 100)
        self.assertTrue(all(item.minutes >= self.config.min_block_minutes for item in tight))

    def test_empty_profile(self):
        self.assertEqual(review_plan({"courses": []}), [])
        empty_course = {"courses": [{"course_key": "c", "topics": []}]}
        self.assertEqual(review_plan(empty_course), [])
        for item in self.plan:
            if item.mastery >= 1.0:
                self.fail("掌握度为 1 的知识点不应获得复习预算")

    def test_unknown_practice_time_and_zero_exam_weight(self):
        unknown = make_profile({"c": [{"topic": "t", "mastery": 0.2}]})
        unknown["courses"][0]["topics"][0]["last_practiced_at"] = None
        plan = review_plan(unknown, budget_minutes=60, config=self.config, now=NOW)
        self.assertEqual(len(plan), 1)
        self.assertIn("unknown", plan[0].reason)
        # 考试权重为 0 的课程不需要复习预算。
        ignored = review_plan(self.profile, exam_weights={"c1": 0.0, "c2": 0.0},
                              budget_minutes=60, config=self.config, now=NOW)
        self.assertEqual(ignored, [])

    def test_integration_with_built_profile(self):
        profile = build_profile(PROFILE_EVENTS, now=NOW)
        plan = review_plan(profile, budget_minutes=60, config=self.config, now=NOW)
        self.assertTrue(all(isinstance(item, ReviewAllocation) for item in plan))
        self.assertLessEqual(sum(item.minutes for item in plan), 60)

    def test_is_deterministic(self):
        again = review_plan(self.profile, exam_weights={"c1": 1.0, "c2": 0.2},
                            budget_minutes=180, config=self.config, now=NOW)
        self.assertEqual(again, self.plan)

    def test_invalid_inputs(self):
        with self.assertRaises(ValueError):
            review_plan(None)
        with self.assertRaises(ValueError):
            review_plan({})
        with self.assertRaises(ValueError):
            review_plan({"courses": "courses"})
        with self.assertRaises(ValueError):
            review_plan(self.profile, budget_minutes=0)
        with self.assertRaises(ValueError):
            review_plan(self.profile, budget_minutes=-5)
        with self.assertRaises(ValueError):
            review_plan(self.profile, exam_weights={"c1": 1.5})
        with self.assertRaises(ValueError):
            review_plan(self.profile, config="config")
        bad_mastery = make_profile({"c": [{"topic": "t", "mastery": 1.5}]})
        with self.assertRaises(ValueError):
            review_plan(bad_mastery)
        missing_key = {"courses": [{"topics": []}]}
        with self.assertRaises(ValueError):
            review_plan(missing_key)
        bad_time = make_profile({"c": [{"topic": "t", "mastery": 0.5}]})
        bad_time["courses"][0]["topics"][0]["last_practiced_at"] = "not-a-time"
        with self.assertRaises(ValueError):
            review_plan(bad_time, now=NOW)


if __name__ == "__main__":
    unittest.main()
