"""walk_forward.py 与 optimizer.py：切分、网格与单股寻优防前视。"""
from __future__ import annotations

import math

import numpy as np
import pandas as pd
import pytest

from core.quant.analytics.optimizer import (
    grid_search,
    objective_score,
    select_robust,
    walk_forward_deploy,
    walk_forward_optimize,
)
from core.quant.analytics.walk_forward import split_by_year


def _dates(years: int, start: int = 2016) -> pd.DatetimeIndex:
    return pd.date_range(f"{start}-01-01", periods=252 * years, freq="B")


class TestSplitByYear:
    def test_window_count_and_no_overlap(self):
        dates = _dates(8, 2016)  # 2016..2023
        splits = split_by_year(dates, train_years=3, validate_years=1, test_years=1)
        # 5 年跨度 / 每年滚动：2016 起点 + 滚动到 2019 起点 = 4 个窗口。
        assert len(splits) == 4
        for split in splits:
            assert split.train[-1] < split.validate[0]
            assert split.validate[-1] < split.test[0]

    def test_insufficient_data_returns_empty(self):
        dates = _dates(2, 2016)
        assert split_by_year(dates, train_years=3) == []

    def test_train_validate_test_years(self):
        dates = _dates(5, 2016)
        split = split_by_year(dates, train_years=3, validate_years=1, test_years=1)[0]
        train_years = set(pd.DatetimeIndex(split.train).year)
        assert len(train_years) == 3


class TestGridSearch:
    def test_cartesian_product(self):
        space = {"a": [1, 2], "b": ["x", "y"]}
        result = grid_search(space)
        assert len(result) == 4
        assert result[0] == {"a": 1, "b": "x"}
        assert result[-1] == {"a": 2, "b": "y"}

    def test_empty_space(self):
        assert grid_search({}) == [{}]


class TestObjectiveScore:
    def test_positive_contributions(self):
        metrics = {
            "calmar": 1.0,
            "annualized_return": 0.2,
            "win_rate_lower_bound": 0.5,
        }
        expected = 0.4 * 1.0 + 0.3 * 0.2 + 0.3 * 0.5
        assert objective_score(metrics) == pytest.approx(expected)

    def test_nan_treated_as_zero(self):
        metrics = {
            "calmar": float("nan"),
            "annualized_return": 0.0,
            "win_rate_lower_bound": float("nan"),
        }
        assert objective_score(metrics) == pytest.approx(0.0)


class TestWalkForwardOptimize:
    def _evaluator(self):
        """evaluate：参数值直接映射为指标，trade_count 足够。"""

        def evaluate(params, dates):
            strength = float(params.get("strength", 1.0))
            n = len(dates)
            # calmar 与 annualized_return 随 strength 增大；加入确定性波动。
            calmar = strength * (1.0 + 0.01 * (n % 3))
            return {
                "calmar": calmar,
                "annualized_return": strength * 0.1,
                "win_rate_lower_bound": 0.4,
                "trade_count": 50,
            }

        return evaluate

    def test_higher_strength_ranks_first(self):
        dates = _dates(8, 2016)
        results = walk_forward_optimize(
            self._evaluator(),
            {"strength": [1.0, 2.0, 3.0]},
            dates,
        )
        assert results[0].params["strength"] == 3.0
        assert results[0].rank == 1
        assert results[0].is_robust

    def test_test_segment_not_used_for_selection(self):
        """候选 A 训练/验证好但测试差，候选 B 相反 → A 应排第一。"""
        dates = _dates(8, 2016)

        def evaluate(params, dates):
            label = params["label"]
            n = len(dates)
            year = pd.DatetimeIndex(dates).year.min()
            if label == "A":
                # 训练/验证年份（前 4 年）好，测试年份（后 1 年）差。
                calmar = 10.0 if year < 2020 else 0.0
            else:
                calmar = 0.0 if year < 2020 else 10.0
            return {
                "calmar": calmar,
                "annualized_return": 0.1,
                "win_rate_lower_bound": 0.4,
                "trade_count": 50,
            }

        results = walk_forward_optimize(
            evaluate,
            {"label": ["A", "B"]},
            dates,
        )
        assert results[0].params["label"] == "A"
        # B 的测试段表现好，但选择分低，排名靠后。
        assert results[1].params["label"] == "B"

    def test_insufficient_trades_marked(self):
        dates = _dates(8, 2016)

        def evaluate(params, dates):
            return {
                "calmar": 1.0,
                "annualized_return": 0.1,
                "win_rate_lower_bound": 0.4,
                "trade_count": 2,  # 远低于门槛
            }

        results = walk_forward_optimize(
            evaluate,
            {"strength": [1.0]},
            dates,
            min_trades_all=30,
            min_trades_test=8,
        )
        assert len(results) == 1
        assert results[0].evidence == "insufficient_trades"
        assert not results[0].is_robust
        assert select_robust(results) == []

    def test_select_robust_top_k(self):
        dates = _dates(8, 2016)
        results = walk_forward_optimize(
            self._evaluator(),
            {"strength": [1.0, 2.0, 3.0, 4.0, 5.0, 6.0]},
            dates,
        )
        robust = select_robust(results, top_k=3)
        assert len(robust) == 3
        # 候选只能按训练 + 验证选择分排序，测试稳定性不得反向参与选择。
        scores = [r.selection_score for r in robust]
        assert scores == sorted(scores, reverse=True)

    def test_test_scores_cannot_change_deployed_params(self):
        dates = _dates(5, 2016)

        def evaluator(test_winner):
            def evaluate(params, segment):
                year = pd.DatetimeIndex(segment).year.min()
                if year == 2020:
                    calmar = 100.0 if params["label"] == test_winner else -100.0
                else:
                    calmar = 2.0 if params["label"] == "A" else 1.0
                return {
                    "calmar": calmar,
                    "annualized_return": 0.1,
                    "win_rate_lower_bound": 0.4,
                    "trade_count": 50,
                }

            return evaluate

        first = walk_forward_deploy(
            evaluator("A"), {"label": ["A", "B"]}, dates
        )
        second = walk_forward_deploy(
            evaluator("B"), {"label": ["A", "B"]}, dates
        )

        assert [window.selected_params for window in first.windows] == [
            window.selected_params for window in second.windows
        ]
        assert first.windows[0].selected_params == {"label": "A"}

    def test_deterministic(self):
        dates = _dates(8, 2016)
        first = walk_forward_optimize(
            self._evaluator(), {"strength": [1.0, 2.0, 3.0]}, dates
        )
        second = walk_forward_optimize(
            self._evaluator(), {"strength": [1.0, 2.0, 3.0]}, dates
        )
        assert [r.selection_score for r in first] == [r.selection_score for r in second]
        assert [r.stability for r in first] == [r.stability for r in second]
