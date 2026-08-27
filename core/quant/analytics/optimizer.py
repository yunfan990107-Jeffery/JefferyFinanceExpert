"""网格参数组合与单股 walk-forward 寻优。

设计书 §11：单股寻优不是挑历史最高胜率，而是找在不同时间段仍稳定的
策略模式。流程：
1. 滚动切分（3 年训练 / 1 年验证 / 1 年测试，每年滚动）；
2. 训练段枚举候选；
3. 验证段排序、淘汰过拟合；
4. 候选选择只使用训练 + 验证段，测试段仅做最终评估；
5. 汇总跨窗口稳定性，输出“稳健候选”。

``evaluate`` 由调用方提供（参数 + 日期子集 → 指标字典），本模块不关心
回测如何执行，从而与策略/引擎解耦。
"""
from __future__ import annotations

import itertools
import math
from dataclasses import dataclass
from typing import Any, Callable, Iterable, Mapping, Sequence

import numpy as np
import pandas as pd

from core.quant.analytics.walk_forward import split_by_year

#: 综合目标字段与权重（初始基线，非已证明有效的最终权重，设计书 §11）。
OBJECTIVE_WEIGHTS = {
    "calmar": 0.4,
    "annualized_return": 0.3,
    "win_rate_lower_bound": 0.3,
}

#: 综合目标使用的字段（profit_factor 可能为 inf，仅作展示不参与排序）。
OBJECTIVE_FIELDS = tuple(OBJECTIVE_WEIGHTS)

#: 评估函数：参数组合 + 日期子集 → 指标字典（须含 trade_count）。
EvaluateFn = Callable[[Mapping[str, Any], pd.DatetimeIndex], Mapping[str, float]]


def grid_search(param_space: Mapping[str, Sequence[Any]]) -> list[dict[str, Any]]:
    """参数空间笛卡尔积枚举，返回候选参数组合列表（顺序稳定）。"""
    keys = list(param_space)
    if not keys:
        return [{}]
    values = [list(param_space[key]) for key in keys]
    return [dict(zip(keys, combo)) for combo in itertools.product(*values)]


def objective_score(metrics: Mapping[str, float]) -> float:
    """由指标字典计算综合目标分（越大约好）。"""
    total = 0.0
    for field, weight in OBJECTIVE_WEIGHTS.items():
        value = metrics.get(field, float("nan"))
        total += weight * _safe(value)
    return total


def _safe(value: Any) -> float:
    if value is None:
        return 0.0
    value = float(value)
    if math.isnan(value):
        return 0.0
    if math.isinf(value):
        return 0.0 if value < 0 else 1.0
    return value


@dataclass
class CandidateResult:
    """一个参数组合在滚动窗口上的评估结果。"""

    params: dict[str, Any]
    selection_score: float  # 仅由训练 + 验证段决定
    train_scores: list[float]
    validate_scores: list[float]
    test_scores: list[float]
    test_score_mean: float
    test_score_std: float
    stability: float
    total_trades: int
    min_test_trades: int
    evidence: str
    rank: int = 0

    @property
    def is_robust(self) -> bool:
        return self.evidence == "sufficient"


def walk_forward_optimize(
    evaluate: EvaluateFn,
    param_space: Mapping[str, Sequence[Any]],
    dates: Sequence[Any],
    *,
    train_years: int = 3,
    validate_years: int = 1,
    test_years: int = 1,
    top_k: int = 5,
    min_trades_all: int = 30,
    min_trades_test: int = 8,
) -> list[CandidateResult]:
    """对单个股票执行 walk-forward 参数寻优，返回按选择分降序的候选列表。

    候选选择只用训练 + 验证段目标分；测试段仅用于汇总稳定性与证据门槛，
    不使用测试段重新调参。
    """
    splits = split_by_year(
        dates,
        train_years=train_years,
        validate_years=validate_years,
        test_years=test_years,
    )
    candidates = list(grid_search(param_space))
    if not splits or not candidates:
        return []

    results: list[CandidateResult] = []
    for params in candidates:
        train_scores: list[float] = []
        validate_scores: list[float] = []
        test_scores: list[float] = []
        total_trades = 0
        min_test_trades = math.inf

        for split in splits:
            train_metrics = evaluate(params, split.train)
            validate_metrics = evaluate(params, split.validate)
            test_metrics = evaluate(params, split.test)

            train_scores.append(objective_score(train_metrics))
            validate_scores.append(objective_score(validate_metrics))
            test_scores.append(objective_score(test_metrics))

            total_trades += int(train_metrics.get("trade_count", 0))
            total_trades += int(test_metrics.get("trade_count", 0))
            min_test_trades = min(
                min_test_trades, int(test_metrics.get("trade_count", 0))
            )

        selection_score = float(np.mean(train_scores)) + float(np.mean(validate_scores))
        test_mean = float(np.mean(test_scores))
        test_std = float(np.std(test_scores, ddof=1)) if len(test_scores) > 1 else 0.0
        stability = test_mean / (1.0 + test_std)

        evidence = "sufficient"
        if total_trades < min_trades_all or min_test_trades < min_trades_test:
            evidence = "insufficient_trades"

        results.append(
            CandidateResult(
                params=params,
                selection_score=selection_score,
                train_scores=train_scores,
                validate_scores=validate_scores,
                test_scores=test_scores,
                test_score_mean=test_mean,
                test_score_std=test_std,
                stability=stability,
                total_trades=total_trades,
                min_test_trades=int(min_test_trades),
                evidence=evidence,
            )
        )

    results.sort(key=lambda r: r.selection_score, reverse=True)
    for index, result in enumerate(results):
        result.rank = index + 1
    return results


def select_robust(
    results: Sequence[CandidateResult],
    *,
    top_k: int = 5,
) -> list[CandidateResult]:
    """从结果中选出证据充分、按稳定性排序的稳健候选。"""
    sufficient = [r for r in results if r.is_robust]
    sufficient.sort(key=lambda r: r.stability, reverse=True)
    return sufficient[:top_k]
