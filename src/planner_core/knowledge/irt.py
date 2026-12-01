"""简化 Rasch（单参数 logistic，1PL）模型。

一次作答答对的概率只取决于「学习者能力 θ」与「题目难度 b」之差：

    P(答对) = sigmoid(θ_learner − b_item) = 1 / (1 + exp(−(θ − b)))

拟合是带 L2 正则的联合极大似然：

    L(θ, b) = Σ w · [c·log p + (1−c)·log(1−p)] − λ/2 · (Σ θ² + Σ b²)

其中 ``c`` 允许是 0–1 的软正确度，``w`` 是 0–1 的观测权重。θ 与 b 交替更新，
每个参数用一维牛顿法（对数似然是凹的，牛顿方向稳定），并带回溯线搜索：
只接受让惩罚后目标函数不下降的步长，因此目标函数单调不减。

模型的 θ 与 b 只有差值可识别，所以拟合结束把 b 的均值平移到 0（θ 同步平移，
保持 θ−b 不变）；这样同一份数据不会因为整体平移而得到不同参数。
"""

from __future__ import annotations

import math

from ..core.config import KnowledgeConfig

__all__ = ["RaschModel"]

_LOG_EPS = 1e-12
_SCORE_LIMIT = 8.0


# ------------------------------------------------------------------ 小工具

def _coerce_config(config: KnowledgeConfig | None) -> KnowledgeConfig:
    if config is None:
        return KnowledgeConfig()
    if not isinstance(config, KnowledgeConfig):
        raise ValueError("config 必须是 KnowledgeConfig 或 None。")
    return config


def _number(value, *, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name} 必须是数字，收到 {type(value).__name__}。")
    number = float(value)
    if not math.isfinite(number):
        raise ValueError(f"{name} 必须是有限数字。")
    return number


def _unit_number(value, *, name: str) -> float:
    number = _number(value, name=name)
    if not 0.0 <= number <= 1.0:
        raise ValueError(f"{name} 必须在 0–1 之间。")
    return number


def _sigmoid(value: float) -> float:
    """数值稳定的 sigmoid；结果夹在 ``[_LOG_EPS, 1−_LOG_EPS]`` 内避免 log(0)。"""
    if value >= 0.0:
        if value > 60.0:
            raw = 1.0
        else:
            raw = 1.0 / (1.0 + math.exp(-value))
    else:
        if value < -60.0:
            raw = 0.0
        else:
            exponent = math.exp(value)
            raw = exponent / (1.0 + exponent)
    return min(1.0 - _LOG_EPS, max(_LOG_EPS, raw))


def _clip_score(value: float) -> float:
    """把 θ / b 夹在 ±8 内，防止正则化极弱时参数跑飞。"""
    return min(_SCORE_LIMIT, max(-_SCORE_LIMIT, value))


def _validated_responses(responses) -> list[tuple[str, str, float, float]]:
    """校验作答记录，返回 ``(learner, item, correct, weight)`` 列表。"""
    if isinstance(responses, (str, bytes)) or not isinstance(responses, (list, tuple)):
        raise ValueError("responses 必须是列表：每条是 {learner, item, correct, weight?}。")
    rows: list[tuple[str, str, float, float]] = []
    for index, record in enumerate(responses):
        if not isinstance(record, dict):
            raise ValueError(f"第 {index} 条作答必须是对象。")
        learner = record.get("learner")
        item = record.get("item")
        if not isinstance(learner, str) or not learner.strip():
            raise ValueError(f"第 {index} 条作答缺少 learner。")
        if not isinstance(item, str) or not item.strip():
            raise ValueError(f"第 {index} 条作答缺少 item。")
        if "correct" not in record:
            raise ValueError(f"第 {index} 条作答缺少 correct。")
        correct_value = record["correct"]
        if isinstance(correct_value, bool):
            correct = 1.0 if correct_value else 0.0
        else:
            correct = _unit_number(correct_value, name=f"第 {index} 条作答的 correct")
        weight = _unit_number(record.get("weight", 1.0), name=f"第 {index} 条作答的 weight")
        rows.append((learner, item, correct, weight))
    return rows


# ------------------------------------------------------------------ 模型

class RaschModel:
    """简化 Rasch 模型：交替牛顿法拟合学习者能力与题目难度。"""

    def __init__(self, config: KnowledgeConfig | None = None) -> None:
        self.config = _coerce_config(config)
        self._theta: dict[str, float] = {}
        self._difficulty: dict[str, float] = {}
        self.iterations = 0

    # ---------------------------------------------------------- 公开接口

    def fit(self, responses, iterations=None) -> dict:
        """带 L2 正则的联合极大似然。

        ``responses`` 中每条记录含 ``learner``、``item``、``correct``（bool 或 0–1）
        和可选的 ``weight``（默认 1）。返回
        ``{"theta": {learner: float}, "difficulty": {item: float}, "iterations": int}``。
        空输入不报错，返回三份空结果。
        """
        data = _validated_responses(responses)
        if iterations is None:
            total_iterations = int(self.config.irt_iterations)
        else:
            if isinstance(iterations, bool) or not isinstance(iterations, int) or iterations <= 0:
                raise ValueError("iterations 必须是正整数。")
            total_iterations = iterations
        if not data:
            self._theta = {}
            self._difficulty = {}
            self.iterations = 0
            return {"theta": {}, "difficulty": {}, "iterations": 0}

        learners = sorted({row[0] for row in data})
        items = sorted({row[1] for row in data})
        theta = {name: 0.0 for name in learners}
        difficulty = {name: 0.0 for name in items}
        by_learner = {name: [] for name in learners}
        by_item = {name: [] for name in items}
        for learner, item, correct, weight in data:
            by_learner[learner].append((item, correct, weight))
            by_item[item].append((learner, correct, weight))

        regularization = max(0.0, float(self.config.irt_regularization))
        damping = min(1.0, max(0.01, float(self.config.irt_learning_rate)))

        def objective(theta_map: dict[str, float], difficulty_map: dict[str, float]) -> float:
            total = 0.0
            for learner, item, correct, weight in data:
                probability = _sigmoid(theta_map[learner] - difficulty_map[item])
                total += weight * (correct * math.log(probability)
                                   + (1.0 - correct) * math.log(1.0 - probability))
            total -= 0.5 * regularization * (
                sum(value * value for value in theta_map.values())
                + sum(value * value for value in difficulty_map.values()))
            return total

        def learner_delta(learner: str) -> float:
            gradient = 0.0
            curvature = 0.0
            for item, correct, weight in by_learner[learner]:
                probability = _sigmoid(theta[learner] - difficulty[item])
                gradient += weight * (correct - probability)
                curvature += weight * probability * (1.0 - probability)
            gradient -= regularization * theta[learner]
            curvature += regularization
            if curvature <= 0.0:
                return 0.0
            return gradient / curvature

        def item_delta(item: str) -> float:
            gradient = 0.0
            curvature = 0.0
            for learner, correct, weight in by_item[item]:
                probability = _sigmoid(theta[learner] - difficulty[item])
                gradient += weight * (probability - correct)
                curvature += weight * probability * (1.0 - probability)
            gradient -= regularization * difficulty[item]
            curvature += regularization
            if curvature <= 0.0:
                return 0.0
            return gradient / curvature

        def improve(maps: dict[str, float], deltas: dict[str, float],
                    reference: float, evaluate) -> tuple[dict[str, float], float, float]:
            """沿牛顿方向回溯线搜索；只接受目标函数不下降的步长。"""
            largest = max(abs(value) for value in deltas.values()) if deltas else 0.0
            if largest <= 1e-12:
                return maps, reference, 0.0
            for attempt in range(40):
                trial = damping * (0.5 ** attempt)
                if trial < 1e-9:
                    break
                candidate = {name: _clip_score(maps[name] + trial * deltas[name]) for name in maps}
                value = evaluate(candidate)
                if value >= reference - 1e-12:
                    applied = max(abs(trial * delta) for delta in deltas.values())
                    return candidate, value, applied
            return maps, reference, 0.0

        current = objective(theta, difficulty)
        used_iterations = 0
        for step in range(total_iterations):
            theta_deltas = {name: learner_delta(name) for name in learners}
            theta, current, applied_theta = improve(
                theta, theta_deltas, current, lambda candidate: objective(candidate, difficulty))
            difficulty_deltas = {name: item_delta(name) for name in items}
            difficulty, current, applied_difficulty = improve(
                difficulty, difficulty_deltas, current, lambda candidate: objective(theta, candidate))
            used_iterations = step + 1
            if max(applied_theta, applied_difficulty) < 1e-9:
                break

        shift = sum(difficulty.values()) / len(difficulty)
        self._theta = {name: _clip_score(value - shift) for name, value in theta.items()}
        self._difficulty = {name: _clip_score(value - shift) for name, value in difficulty.items()}
        self.iterations = used_iterations
        return {"theta": dict(self._theta), "difficulty": dict(self._difficulty),
                "iterations": self.iterations}

    def ability(self, learner) -> float:
        """学习者的能力 θ；没见过的学习者返回先验 0。"""
        return float(self._theta.get(self._validate_name(learner, "learner"), 0.0))

    def difficulty(self, item) -> float:
        """题目的难度 b；没见过的题目返回先验 0。"""
        return float(self._difficulty.get(self._validate_name(item, "item"), 0.0))

    def probability(self, learner, item) -> float:
        """预测该学习者答对该题的概率，落在 0–1 开区间内。"""
        return _sigmoid(self.ability(learner) - self.difficulty(item))

    def to_dict(self) -> dict:
        """序列化成可 JSON 化的字典（含配置，便于 ``from_dict`` 还原）。"""
        return {
            "theta": dict(sorted(self._theta.items())),
            "difficulty": dict(sorted(self._difficulty.items())),
            "iterations": int(self.iterations),
            "config": self.config.to_dict(),
        }

    @classmethod
    def from_dict(cls, data: dict) -> "RaschModel":
        """从 ``to_dict`` 的输出还原模型。"""
        if not isinstance(data, dict):
            raise ValueError("RaschModel.from_dict 需要对象。")
        config_data = data.get("config")
        config = KnowledgeConfig.from_dict(config_data) if isinstance(config_data, dict) else None
        model = cls(config)
        model._theta = _validated_scores(data.get("theta", {}), "theta")
        model._difficulty = _validated_scores(data.get("difficulty", {}), "difficulty")
        iterations = data.get("iterations", 0)
        if isinstance(iterations, bool) or not isinstance(iterations, int) or iterations < 0:
            raise ValueError("iterations 必须是非负整数。")
        model.iterations = iterations
        return model

    # ---------------------------------------------------------- 内部

    @staticmethod
    def _validate_name(value, field: str) -> str:
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"{field} 必须是非空字符串。")
        return value


def _validated_scores(raw, field: str) -> dict[str, float]:
    """校验 ``{名称: 数值}`` 形式的参数表。"""
    if not isinstance(raw, dict):
        raise ValueError(f"{field} 必须是对象。")
    result: dict[str, float] = {}
    for name, value in raw.items():
        if not isinstance(name, str) or not name.strip():
            raise ValueError(f"{field} 的键必须是非空字符串。")
        result[name] = _clip_score(_number(value, name=f"{field}.{name}"))
    return dict(sorted(result.items()))
