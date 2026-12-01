"""标准贝叶斯知识追踪（Bayesian Knowledge Tracing, BKT）。

模型只有两个潜状态——「未掌握」和「已掌握」——以及四个参数：

* ``p_l0``：第一次练习之前就已掌握的概率（初始状态分布）；
* ``p_transit``：每次练习之后从「未掌握」迁移到「已掌握」的概率；
* ``p_slip``：已经掌握却答错的概率（失误）；
* ``p_guess``：尚未掌握却答对的概率（猜对）。

观测允许是 0–1 的软正确度（例如部分得分），也可以带 0–1 的观测权重。
权重通过把该次观测的似然取 ``w`` 次幂（等价于对数似然乘以 ``w``）生效，
可以理解为「小数条证据」：``w=0`` 的观测完全不影响结果。

拟合用 EM（Baum-Welch）：

* E 步做前向-后向递推，每一步都归一化，长序列也不会下溢；
* M 步把四个参数都夹在 ``config.param_floor`` 与 ``config.param_ceiling`` 之间；
* 每轮用新参数重算一次对数似然，若反而变低（夹紧或数值误差导致）就回退并停止，
  所以报告的对数似然随迭代单调不减；
* 为避免落入退化的局部最优，用几组固定初值各跑一次 EM，取对数似然最高的结果。
  初值固定、全程不使用随机数，所以同样的输入必然得到同样的输出。
"""

from __future__ import annotations

import math
from typing import Sequence

from ..core.config import KnowledgeConfig

__all__ = ["BKTModel"]

_PARAM_NAMES = ("p_l0", "p_transit", "p_slip", "p_guess")
_LOG_EPS = 1e-12
_NEG_INF = float("-inf")

# 固定初值：第一组来自 config（尊重调用方的先验），其余两组覆盖「学得快」与
# 「学得慢」两种极端，帮助 EM 跳出退化最优。顺序固定，保证结果可复现。
_FIXED_INITIALISATIONS = (
    {"p_l0": 0.5, "p_transit": 0.3, "p_slip": 0.05, "p_guess": 0.3},
    {"p_l0": 0.1, "p_transit": 0.05, "p_slip": 0.2, "p_guess": 0.1},
)


# ------------------------------------------------------------------ 小工具

def _coerce_config(config: KnowledgeConfig | None) -> KnowledgeConfig:
    """接受 ``KnowledgeConfig`` 或 ``None``，其余类型报 ``ValueError``。"""
    if config is None:
        return KnowledgeConfig()
    if not isinstance(config, KnowledgeConfig):
        raise ValueError("config 必须是 KnowledgeConfig 或 None。")
    return config


def _number(value, *, name: str) -> float:
    """把输入转成有限的浮点数，布尔值和其它类型一律拒绝。"""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name} 必须是数字，收到 {type(value).__name__}。")
    number = float(value)
    if not math.isfinite(number):
        raise ValueError(f"{name} 必须是有限数字。")
    return number


def _unit_number(value, *, name: str) -> float:
    """0–1 之间的数字（含端点）；布尔值按 0/1 理解，方便直接传对错标记。"""
    if isinstance(value, bool):
        return 1.0 if value else 0.0
    number = _number(value, name=name)
    if not 0.0 <= number <= 1.0:
        raise ValueError(f"{name} 必须在 0–1 之间。")
    return number


def _clamp_param(value: float, floor: float, ceiling: float) -> float:
    number = _number(value, name="BKT 参数")
    return min(ceiling, max(floor, number))


def _safe_log(value: float) -> float:
    """``log(0)`` 防护：非正数返回 ``-inf``，由 log-sum-exp 跳过。"""
    if value <= 0.0:
        return _NEG_INF
    return math.log(value)


def _logsumexp(values: Sequence[float]) -> float:
    """两三个数的 log-sum-exp，显式跳过 ``-inf``，避免 ``exp(-inf)`` 问题。"""
    best = max(values)
    if best == _NEG_INF:
        return _NEG_INF
    total = 0.0
    for value in values:
        if value != _NEG_INF:
            total += math.exp(value - best)
    return best + math.log(total)


def _normalised_pair(first: float, second: float) -> tuple[float, float]:
    """把两个对数权重归一化成概率；分母为 0 时退化成均匀分布。"""
    scale = _logsumexp([first, second])
    if scale == _NEG_INF:
        return 0.5, 0.5
    return math.exp(first - scale), math.exp(second - scale)


def _normalised_entropy(probability: float) -> float:
    """以 2 为底的归一化熵：0 表示确定，1 表示最不确定。"""
    p = min(1.0, max(0.0, probability))
    if p <= 0.0 or p >= 1.0:
        return 0.0
    return -(p * math.log2(p) + (1.0 - p) * math.log2(1.0 - p))


def _emission_logs(correct: float, weight: float, slip: float, guess: float) -> tuple[float, float]:
    """一次观测在「已掌握 / 未掌握」下的加权对数似然。"""
    p_known = min(1.0 - _LOG_EPS, max(_LOG_EPS, 1.0 - slip))
    p_unknown = min(1.0 - _LOG_EPS, max(_LOG_EPS, guess))
    known = weight * (correct * math.log(p_known) + (1.0 - correct) * math.log(1.0 - p_known))
    unknown = weight * (correct * math.log(p_unknown) + (1.0 - correct) * math.log(1.0 - p_unknown))
    return known, unknown


# ------------------------------------------------------------------ 输入校验

def _validated_sequences(sequences) -> list[list[float]]:
    """校验 ``list[list[float]]``；返回新的浮点列表（不修改调用方数据）。"""
    if isinstance(sequences, (str, bytes)) or not isinstance(sequences, (list, tuple)):
        raise ValueError("sequences 必须是二维列表：每个元素是一条练习序列。")
    result: list[list[float]] = []
    for row_index, sequence in enumerate(sequences):
        if isinstance(sequence, (str, bytes)) or not isinstance(sequence, (list, tuple)):
            raise ValueError(f"第 {row_index} 条序列必须是列表。")
        values: list[float] = []
        for column_index, value in enumerate(sequence):
            values.append(_unit_number(value, name=f"第 {row_index} 条序列第 {column_index} 个观测"))
        result.append(values)
    return result


def _validated_weights(weights, sequences: Sequence[Sequence[float]]) -> list[list[float]]:
    """校验与 ``sequences`` 同形状的权重；``None`` 表示全为 1。"""
    if weights is None:
        return [[1.0] * len(sequence) for sequence in sequences]
    if isinstance(weights, (str, bytes)) or not isinstance(weights, (list, tuple)):
        raise ValueError("weights 必须是二维列表，或 None。")
    if len(weights) != len(sequences):
        raise ValueError("weights 的外层长度必须与 sequences 相同。")
    result: list[list[float]] = []
    for row_index, (row, sequence) in enumerate(zip(weights, sequences)):
        if isinstance(row, (str, bytes)) or not isinstance(row, (list, tuple)):
            raise ValueError(f"第 {row_index} 条权重必须是列表。")
        if len(row) != len(sequence):
            raise ValueError(f"第 {row_index} 条权重的长度必须与该条序列相同。")
        result.append([_unit_number(value, name=f"第 {row_index} 条权重第 {index} 个值")
                       for index, value in enumerate(row)])
    return result


def _weight_vector(weight, length: int) -> list[float]:
    """把单条序列的权重参数展开成与序列等长的列表。"""
    if weight is None:
        return [1.0] * length
    if isinstance(weight, bool):
        raise ValueError("weight 必须是 0–1 的数字或等长列表。")
    if isinstance(weight, (int, float)):
        value = _unit_number(weight, name="weight")
        return [value] * length
    if isinstance(weight, (list, tuple)):
        if len(weight) != length:
            raise ValueError("weight 列表的长度必须与 sequence 相同。")
        return [_unit_number(value, name=f"weight 第 {index} 个值") for index, value in enumerate(weight)]
    raise ValueError("weight 必须是 0–1 的数字、等长列表或 None。")


# ------------------------------------------------------------------ 模型

class BKTModel:
    """标准 BKT：EM 拟合四个参数，并提供掌握度 / 不确定度查询。"""

    def __init__(self, config: KnowledgeConfig | None = None) -> None:
        self.config = _coerce_config(config)
        floor, ceiling = self.config.param_floor, self.config.param_ceiling
        self.p_l0 = _clamp_param(self.config.p_l0, floor, ceiling)
        self.p_transit = _clamp_param(self.config.p_transit, floor, ceiling)
        self.p_slip = _clamp_param(self.config.p_slip, floor, ceiling)
        self.p_guess = _clamp_param(self.config.p_guess, floor, ceiling)
        self.log_likelihood = 0.0
        self.iterations = 0

    # ---------------------------------------------------------- 公开接口

    def fit(self, sequences, weights=None) -> dict:
        """用 EM 拟合四个参数。

        ``sequences`` 是若干条练习序列（每条序列属于一个学习者），元素为 0–1 的
        软正确度；``weights`` 是同形状的 0–1 观测权重或 ``None``。空序列安全跳过，
        全部为空时把参数设回 config 的默认值并返回 ``iterations=0``。
        """
        seqs = _validated_sequences(sequences)
        wts = _validated_weights(weights, seqs)
        pairs = [(sequence, weight) for sequence, weight in zip(seqs, wts)
                 if sequence and any(value > 0.0 for value in weight)]
        if not pairs:
            self._reset_to_config()
            return self._result()

        best_params: dict | None = None
        best_ll = _NEG_INF
        best_iterations = 0
        for initial in self._initialisations():
            params, ll, iterations = self._run_em(pairs, initial)
            if best_params is None or ll > best_ll + 1e-12:
                best_params, best_ll, best_iterations = params, ll, iterations
        self._apply(best_params or self._params())
        self.log_likelihood = best_ll
        self.iterations = best_iterations
        return self._result()

    def posterior(self, sequence, weight=None) -> list[float]:
        """返回每个观测之后 ``P(已掌握 | 观测 1..t)``，长度与 ``sequence`` 相同。"""
        seq = [_unit_number(value, name=f"sequence 第 {index} 个观测")
               for index, value in enumerate(self._validated_single(sequence))]
        if not seq:
            return []
        wts = _weight_vector(weight, len(seq))
        alphas, _known, _unknown, _ll = self._forward(seq, wts, self._params())
        return [min(1.0, max(0.0, math.exp(alpha[1]))) for alpha in alphas]

    def mastery(self, sequence, weight=None) -> float:
        """最后一个观测之后的掌握概率；空序列返回 ``p_l0``。"""
        values = self.posterior(sequence, weight)
        return values[-1] if values else float(self.p_l0)

    def uncertainty(self, sequence, weight=None) -> float:
        """最终掌握概率的归一化熵：0 表示确定，1 表示最不确定。"""
        return _normalised_entropy(self.mastery(sequence, weight))

    def to_dict(self) -> dict:
        """序列化成可 JSON 化的字典（含配置，便于 ``from_dict`` 还原）。"""
        return {
            **self._params(),
            "log_likelihood": float(self.log_likelihood),
            "iterations": int(self.iterations),
            "config": self.config.to_dict(),
        }

    @classmethod
    def from_dict(cls, data: dict) -> "BKTModel":
        """从 ``to_dict`` 的输出还原模型；缺省字段回退到 config 默认值。"""
        if not isinstance(data, dict):
            raise ValueError("BKTModel.from_dict 需要对象。")
        config_data = data.get("config")
        config = KnowledgeConfig.from_dict(config_data) if isinstance(config_data, dict) else None
        model = cls(config)
        floor, ceiling = model.config.param_floor, model.config.param_ceiling
        for name in _PARAM_NAMES:
            if name in data:
                setattr(model, name, _clamp_param(data[name], floor, ceiling))
        if "log_likelihood" in data:
            model.log_likelihood = _number(data["log_likelihood"], name="log_likelihood")
        if "iterations" in data:
            iterations = data["iterations"]
            if isinstance(iterations, bool) or not isinstance(iterations, int) or iterations < 0:
                raise ValueError("iterations 必须是非负整数。")
            model.iterations = iterations
        return model

    # ---------------------------------------------------------- 内部：参数

    def _params(self) -> dict:
        return {name: float(getattr(self, name)) for name in _PARAM_NAMES}

    def _result(self) -> dict:
        """``fit`` 的返回结构（四个参数 + 对数似然 + 迭代次数）。"""
        return {**self._params(), "log_likelihood": float(self.log_likelihood),
                "iterations": int(self.iterations)}

    def _apply(self, params: dict) -> None:
        for name in _PARAM_NAMES:
            setattr(self, name, float(params[name]))

    def _reset_to_config(self) -> None:
        floor, ceiling = self.config.param_floor, self.config.param_ceiling
        self._apply({name: _clamp_param(getattr(self.config, name), floor, ceiling)
                     for name in _PARAM_NAMES})
        self.log_likelihood = 0.0
        self.iterations = 0

    def _initialisations(self) -> list[dict]:
        floor, ceiling = self.config.param_floor, self.config.param_ceiling
        initial: list[dict] = [{name: _clamp_param(getattr(self.config, name), floor, ceiling)
                                for name in _PARAM_NAMES}]
        for candidate in _FIXED_INITIALISATIONS:
            params = {name: _clamp_param(candidate[name], floor, ceiling) for name in _PARAM_NAMES}
            if all(abs(params[name] - initial[0][name]) > 1e-12 for name in _PARAM_NAMES):
                initial.append(params)
        return initial

    @staticmethod
    def _validated_single(sequence) -> list:
        if isinstance(sequence, (str, bytes)) or not isinstance(sequence, (list, tuple)):
            raise ValueError("sequence 必须是 0–1 数字的列表。")
        return list(sequence)

    # ---------------------------------------------------------- 内部：前向

    def _forward(self, sequence: Sequence[float], weights: Sequence[float], params: dict):
        """前向递推；返回（逐步归一化的 alpha、已知/未知发射对数、对数似然）。"""
        p_l0 = params["p_l0"]
        p_transit = params["p_transit"]
        slip = params["p_slip"]
        guess = params["p_guess"]

        known_logs: list[float] = []
        unknown_logs: list[float] = []
        for correct, weight in zip(sequence, weights):
            known, unknown = _emission_logs(correct, weight, slip, guess)
            known_logs.append(known)
            unknown_logs.append(unknown)

        log_l0 = _safe_log(p_l0)
        log_not_l0 = _safe_log(1.0 - p_l0)
        log_stay_unknown = _safe_log(1.0 - p_transit)
        log_become_known = _safe_log(p_transit)

        alphas: list[list[float]] = []
        total = 0.0
        first_unknown = log_not_l0 + unknown_logs[0]
        first_known = log_l0 + known_logs[0]
        scale = _logsumexp([first_unknown, first_known])
        alphas.append([first_unknown - scale, first_known - scale])
        total += scale

        for index in range(1, len(sequence)):
            previous = alphas[-1]
            raw_unknown = previous[0] + log_stay_unknown + unknown_logs[index]
            raw_known = _logsumexp([previous[0] + log_become_known, previous[1]]) + known_logs[index]
            scale = _logsumexp([raw_unknown, raw_known])
            alphas.append([raw_unknown - scale, raw_known - scale])
            total += scale

        return alphas, known_logs, unknown_logs, total

    def _log_likelihood(self, pairs: Sequence[tuple[list[float], list[float]]], params: dict) -> float:
        total = 0.0
        for sequence, weights in pairs:
            _alphas, _known, _unknown, ll = self._forward(sequence, weights, params)
            total += ll
        return total

    # ---------------------------------------------------------- 内部：EM

    def _run_em(self, pairs, initial: dict) -> tuple[dict, float, int]:
        """从一组初值出发跑 EM；返回（参数、对数似然、实际迭代次数）。"""
        floor, ceiling = self.config.param_floor, self.config.param_ceiling
        tolerance = self.config.em_tolerance
        params = {name: _clamp_param(initial[name], floor, ceiling) for name in _PARAM_NAMES}
        best_ll = self._log_likelihood(pairs, params)
        iterations = 0
        for step in range(1, self.config.em_iterations + 1):
            stats = self._estep(pairs, params)
            candidate = self._mstep(params, stats)
            candidate_ll = self._log_likelihood(pairs, candidate)
            if candidate_ll < best_ll - 1e-9:
                # 夹紧或数值误差使似然下降：保留上一轮参数，停止。
                break
            delta = max(abs(candidate[name] - params[name]) for name in _PARAM_NAMES)
            params = candidate
            best_ll = candidate_ll
            iterations = step
            if delta <= tolerance:
                break
        return params, best_ll, iterations

    def _estep(self, pairs, params: dict) -> dict:
        """前向-后向统计：初始状态、迁移、失误、猜对的加权计数。"""
        p_transit = params["p_transit"]
        log_stay_unknown = _safe_log(1.0 - p_transit)
        log_become_known = _safe_log(p_transit)
        stats = {
            "ll": 0.0,
            "l0_num": 0.0, "l0_den": 0.0,
            "trans_num": 0.0, "trans_den": 0.0,
            "slip_num": 0.0, "slip_den": 0.0,
            "guess_num": 0.0, "guess_den": 0.0,
        }
        for sequence, weights in pairs:
            alphas, known_logs, unknown_logs, ll = self._forward(sequence, weights, params)
            stats["ll"] += ll
            length = len(sequence)
            betas: list[list[float]] = [[0.0, 0.0] for _ in range(length)]
            for index in range(length - 2, -1, -1):
                nxt = betas[index + 1]
                raw_unknown = _logsumexp([
                    log_stay_unknown + unknown_logs[index + 1] + nxt[0],
                    log_become_known + known_logs[index + 1] + nxt[1],
                ])
                raw_known = known_logs[index + 1] + nxt[1]
                scale = _logsumexp([raw_unknown, raw_known])
                betas[index] = [raw_unknown - scale, raw_known - scale]

            for index in range(length):
                gamma_unknown, gamma_known = _normalised_pair(
                    alphas[index][0] + betas[index][0],
                    alphas[index][1] + betas[index][1],
                )
                correct = sequence[index]
                weight = weights[index]
                if index == 0:
                    stats["l0_num"] += gamma_known
                    stats["l0_den"] += 1.0
                stats["slip_num"] += weight * gamma_known * (1.0 - correct)
                stats["slip_den"] += weight * gamma_known
                stats["guess_num"] += weight * gamma_unknown * correct
                stats["guess_den"] += weight * gamma_unknown
                if index < length - 1:
                    xi_unknown_unknown = (alphas[index][0] + log_stay_unknown
                                          + unknown_logs[index + 1] + betas[index + 1][0])
                    xi_unknown_known = (alphas[index][0] + log_become_known
                                        + known_logs[index + 1] + betas[index + 1][1])
                    xi_known_known = (alphas[index][1] + known_logs[index + 1]
                                      + betas[index + 1][1])
                    scale = _logsumexp([xi_unknown_unknown, xi_unknown_known, xi_known_known])
                    if scale != _NEG_INF:
                        stats["trans_num"] += math.exp(xi_unknown_known - scale)
                    stats["trans_den"] += gamma_unknown
        return stats

    def _mstep(self, params: dict, stats: dict) -> dict:
        """加权 M 步：四个参数分别取后验计数比，并夹在 config 上下界内。"""
        floor, ceiling = self.config.param_floor, self.config.param_ceiling

        def ratio(numerator: float, denominator: float, fallback: float) -> float:
            if denominator <= 1e-12:
                return fallback
            value = numerator / denominator
            if not math.isfinite(value):
                return fallback
            return _clamp_param(value, floor, ceiling)

        return {
            "p_l0": ratio(stats["l0_num"], stats["l0_den"], params["p_l0"]),
            "p_transit": ratio(stats["trans_num"], stats["trans_den"], params["p_transit"]),
            "p_slip": ratio(stats["slip_num"], stats["slip_den"], params["p_slip"]),
            "p_guess": ratio(stats["guess_num"], stats["guess_den"], params["p_guess"]),
        }
