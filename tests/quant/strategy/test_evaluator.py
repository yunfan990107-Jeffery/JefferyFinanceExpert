"""evaluator.py：信号帧、条件树求值（Kleene 三值逻辑）、组合分与排序。"""
from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from core.quant.errors import StrategyValidationError
from core.quant.factors import scoring
from core.quant.strategy.evaluator import (
    build_signal_frame,
    evaluate_condition,
    evaluate_entry,
    evaluate_exit,
    rank,
)
from core.quant.strategy.loader import parse_strategy
from core.quant.strategy.models import Condition
from tests.quant.factors.conftest import make_bars, random_walk_bars


def _frame() -> pd.DataFrame:
    return pd.DataFrame(
        {
            "a.score": [10.0, 65.0, np.nan, 80.0],
            "a.hit": [True, True, pd.NA, False],
        }
    )


class TestConditionTree:
    def test_leaf_numeric(self):
        tree = Condition.model_validate({"field": "a.score", "op": "gte", "value": 65})
        result = evaluate_condition(tree, _frame())
        assert result.tolist() == [False, True, pd.NA, True]

    def test_leaf_bool(self):
        tree = Condition.model_validate({"field": "a.hit", "op": "eq", "value": True})
        result = evaluate_condition(tree, _frame())
        assert result.tolist() == [True, True, pd.NA, False]

    def test_all_is_and_with_kleene(self):
        tree = Condition.model_validate(
            {
                "all": [
                    {"field": "a.score", "op": "gte", "value": 10},
                    {"field": "a.hit", "op": "eq", "value": True},
                ]
            }
        )
        result = evaluate_condition(tree, _frame())
        # True & NA → NA；False & NA → False。
        assert result.tolist() == [True, True, pd.NA, False]

    def test_any_is_or_with_kleene(self):
        tree = Condition.model_validate(
            {
                "any": [
                    {"field": "a.score", "op": "gte", "value": 70},
                    {"field": "a.hit", "op": "eq", "value": True},
                ]
            }
        )
        result = evaluate_condition(tree, _frame())
        # True | NA → True。
        assert result.tolist() == [True, True, pd.NA, True]

    def test_not_propagates_na(self):
        tree = Condition.model_validate(
            {"not": {"field": "a.score", "op": "gte", "value": 65}}
        )
        result = evaluate_condition(tree, _frame())
        assert result.tolist() == [True, False, pd.NA, False]

    def test_nested_tree(self):
        tree = Condition.model_validate(
            {
                "all": [
                    {
                        "any": [
                            {"field": "a.score", "op": "lt", "value": 20},
                            {"field": "a.score", "op": "gt", "value": 75},
                        ]
                    },
                    {"not": {"field": "a.hit", "op": "eq", "value": False}},
                ]
            }
        )
        result = evaluate_condition(tree, _frame())
        assert result.tolist() == [True, False, pd.NA, False]

    def test_unknown_field_rejected(self):
        tree = Condition.model_validate({"field": "nope", "op": "eq", "value": 1})
        with pytest.raises(StrategyValidationError):
            evaluate_condition(tree, _frame())


class TestSignalFrame:
    def test_columns_prefixed_by_factor_ref(self):
        spec = parse_strategy(
            {
                "strategy_id": "t",
                "version": "1.0.0",
                "universe": "current_mainboard_non_st",
                "factors": [{"name": "price_volume.double_up_five.v1"}],
                "entry": {
                    "field": "price_volume.double_up_five.v1.hit",
                    "op": "eq",
                    "value": True,
                },
            }
        )
        bars = make_bars([8.0] * 5 + [9.0, 10.0, 10.0, 10.0, 10.0, 10.0],
                         [100.0] * 6 + [300.0] + [100.0] * 4)
        frame = build_signal_frame(spec, bars)
        assert "ts_code" in frame.columns and "trade_date" in frame.columns
        assert "price_volume.double_up_five.v1.hit" in frame.columns
        assert "price_volume.double_up_five.v1.score_0_100" in frame.columns
        assert "composite_score" not in frame.columns

    def test_composite_score_computed_when_referenced(self):
        spec = parse_strategy(
            {
                "strategy_id": "t",
                "version": "1.0.0",
                "universe": "current_mainboard_non_st",
                "factors": [
                    {"name": "zg.b1.v1"},
                    {"name": "zg.brick.v1"},
                    {"name": "price_volume.double_up_five.v1"},
                ],
                "entry": {"field": "composite_score", "op": "gte", "value": 0},
                "ranking": {"field": "composite_score", "direction": "desc"},
            }
        )
        bars = random_walk_bars(6, 160)
        frame = build_signal_frame(spec, bars)
        expected = scoring.composite_score(
            frame["zg.b1.v1.score_0_100"],
            frame["zg.brick.v1.score_0_100"],
            frame["price_volume.double_up_five.v1.score_0_100"],
        )
        pd.testing.assert_series_equal(
            frame["composite_score"], expected, check_names=False
        )


class TestEntryExit:
    def test_entry_matches_hit_column(self):
        spec = parse_strategy(
            {
                "strategy_id": "t",
                "version": "1.0.0",
                "universe": "current_mainboard_non_st",
                "factors": [{"name": "price_volume.double_up_five.v1"}],
                "entry": {
                    "field": "price_volume.double_up_five.v1.hit",
                    "op": "eq",
                    "value": True,
                },
            }
        )
        bars = make_bars([8.0] * 5 + [9.0, 10.0, 10.0, 10.0, 10.0, 10.0],
                         [100.0] * 6 + [300.0] + [100.0] * 4)
        frame = build_signal_frame(spec, bars)
        signal = evaluate_entry(spec, frame)
        assert signal.fillna(False).astype(bool).tolist() == (
            frame["price_volume.double_up_five.v1.hit"]
            .fillna(False)
            .astype(bool)
            .tolist()
        )

    def test_exit_none_when_not_defined(self):
        spec = parse_strategy(
            {
                "strategy_id": "t",
                "version": "1.0.0",
                "universe": "current_mainboard_non_st",
                "factors": [{"name": "zg.b1.v1"}],
                "entry": {"field": "zg.b1.v1.compat_hit_4_of_5", "op": "eq", "value": True},
            }
        )
        frame = build_signal_frame(spec, make_bars([10.0] * 30))
        assert evaluate_exit(spec, frame) is None


class TestRank:
    def test_rank_desc_and_signal_filter(self):
        spec = parse_strategy(
            {
                "strategy_id": "t",
                "version": "1.0.0",
                "universe": "current_mainboard_non_st",
                "factors": [{"name": "zg.b1.v1"}],
                "entry": {"field": "zg.b1.v1.compat_hit_4_of_5", "op": "eq", "value": True},
                "ranking": {"field": "zg.b1.v1.score_0_100", "direction": "desc"},
            }
        )
        bars = pd.concat(
            [
                random_walk_bars(1, 160, ts_code="600000.SH"),
                random_walk_bars(2, 160, ts_code="000001.SZ"),
            ],
            ignore_index=True,
        )
        frame = build_signal_frame(spec, bars)
        signal = evaluate_entry(spec, frame)
        ranked = rank(spec, frame, signal)

        assert len(ranked) == int(signal.fillna(False).sum())
        values = ranked["zg.b1.v1.score_0_100"]
        finite = values.dropna()
        assert finite.is_monotonic_decreasing
        assert "__signal__" not in ranked.columns

    def test_rank_ascending(self):
        spec = parse_strategy(
            {
                "strategy_id": "t",
                "version": "1.0.0",
                "universe": "current_mainboard_non_st",
                "factors": [{"name": "zg.b1.v1"}],
                "entry": {"field": "zg.b1.v1.compat_hit_4_of_5", "op": "eq", "value": True},
                "ranking": {"field": "zg.b1.v1.score_0_100", "direction": "asc"},
            }
        )
        bars = random_walk_bars(3, 160)
        frame = build_signal_frame(spec, bars)
        ranked = rank(spec, frame)
        values = ranked["zg.b1.v1.score_0_100"]
        finite = values.dropna()
        assert finite.is_monotonic_increasing

    def test_rank_without_ranking_keeps_order(self):
        spec = parse_strategy(
            {
                "strategy_id": "t",
                "version": "1.0.0",
                "universe": "current_mainboard_non_st",
                "factors": [{"name": "zg.b1.v1"}],
                "entry": {"field": "zg.b1.v1.compat_hit_4_of_5", "op": "eq", "value": True},
            }
        )
        bars = random_walk_bars(4, 160)
        frame = build_signal_frame(spec, bars)
        ranked = rank(spec, frame)
        assert ranked["ts_code"].tolist() == frame["ts_code"].tolist()
