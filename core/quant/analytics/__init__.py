"""量化分析层：指标、实验、报告、walk-forward 与寻优（Q5）。"""
from __future__ import annotations

from core.quant.analytics.metrics import (
    build_trades,
    build_trade_episodes,
    compute_metrics,
    reject_reason_counts,
)
from core.quant.analytics.experiments import InMemoryExperimentStore
from core.quant.analytics.optimizer import (
    CandidateResult,
    grid_search,
    objective_score,
    select_robust,
    walk_forward_deploy,
    walk_forward_optimize,
)
from core.quant.analytics.report import build_report, to_json, to_markdown
from core.quant.analytics.walk_forward import WalkForwardSplit, split_by_year

__all__ = [
    "build_trades",
    "build_trade_episodes",
    "compute_metrics",
    "reject_reason_counts",
    "InMemoryExperimentStore",
    "CandidateResult",
    "grid_search",
    "objective_score",
    "select_robust",
    "walk_forward_deploy",
    "walk_forward_optimize",
    "build_report",
    "to_json",
    "to_markdown",
    "WalkForwardSplit",
    "split_by_year",
]
