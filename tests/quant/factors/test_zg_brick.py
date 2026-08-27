"""zg_brick.py：砖型图 v1 黄金样本与入场信号。"""
from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from core.quant.factors import compute_factor_by_ref
from tests.quant.factors.conftest import make_bars, random_walk_bars


def _compute(bars, params=None):
    return compute_factor_by_ref("zg.brick", bars, params)


class TestGoldenLegacyBrick:
    def test_matches_calc_brick_column_by_column(self):
        from core.zg_indicators import calc_brick, yellow_line

        for seed in (2, 13, 77):
            bars = random_walk_bars(seed, 260)
            result = _compute(bars)
            legacy = calc_brick(
                bars["continuous_high"], bars["continuous_low"], bars["continuous_close"]
            )
            for new_col, old_col in [
                ("brick_value", "brick_val"),
                ("is_red", "is_red"),
                ("green_to_red", "green_to_red"),
                ("red_to_green", "red_to_green"),
                ("red_count", "red_count"),
                ("green_count", "green_count"),
                ("strength", "strength"),
            ]:
                pd.testing.assert_series_equal(
                    result[new_col], legacy[old_col], check_names=False, check_dtype=False
                )
            # close_above_yellow 与旧黄线一致。
            yl = yellow_line(bars["continuous_close"])
            expected_above = bars["continuous_close"] > yl
            assert (
                result["close_above_yellow"].fillna(False).astype(bool).tolist()
                == expected_above.tolist()
            )


class TestEntrySignals:
    def test_basic_and_strong(self):
        bars = random_walk_bars(8, 260)
        result = _compute(bars)
        basic = result["basic_entry_signal"].fillna(False).astype(bool)
        expected_basic = (
            result["green_to_red"].astype(bool)
            & result["close_above_yellow"].fillna(False).astype(bool)
        )
        assert basic.tolist() == expected_basic.tolist()
        strong = result["strong_entry_signal"].fillna(False).astype(bool)
        expected_strong = basic & (result["strength"] > 0.67)
        assert strong.tolist() == expected_strong.tolist()

    def test_strong_ratio_param_boundary(self):
        bars = random_walk_bars(31, 260)
        default = _compute(bars)
        # 把强红阈值调到无穷大 → 强信号永不触发。
        never = _compute(bars, {"strong_ratio": 1e9})
        assert not bool(never["strong_entry_signal"].fillna(False).any())
        assert default["strong_entry_signal"].fillna(False).dtype == "boolean"

    def test_score_in_range(self):
        bars = random_walk_bars(17, 200)
        score = _compute(bars)["score_0_100"]
        finite = score.dropna()
        assert ((finite >= 0.0) & (finite <= 100.0)).all()


class TestDeterministicShape:
    def test_counts_start_from_zero_or_one(self):
        bars = make_bars([10.0, 10.1, 10.2, 10.3, 10.4])
        result = _compute(bars)
        # 首日 bp=0、bv 可能 >0；红绿计数为非负整数且从 1 开始累计。
        assert result["red_count"].min() >= 0
        assert result["green_count"].min() >= 0
        assert result["strength"].iloc[1] == 0.0  # i<=1 时 prev_bar=0
