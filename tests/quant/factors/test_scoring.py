"""scoring.py：评分形状、主项权重与组合分。"""
from __future__ import annotations

import math

import numpy as np
import pandas as pd
import pytest

from core.quant.factors import scoring


def _series(values):
    return pd.Series(values, dtype=float)


def _assert_values(actual, expected):
    """逐元素比较；NaN 与 NaN 视为相等。"""
    assert len(actual) == len(expected), f"length {len(actual)} != {len(expected)}"
    for i, (a, e) in enumerate(zip(actual, expected)):
        if isinstance(e, float) and math.isnan(e):
            assert pd.isna(a), f"index {i}: expected NaN, got {a}"
        else:
            assert a == pytest.approx(e), f"index {i}: {a} != {e}"


class TestShapes:
    def test_capped_linear_score(self):
        s = _series([0.5, 1.0, 1.75, 2.5, 3.0, np.nan])
        result = scoring.capped_linear_score(s, floor=1.0, cap=2.5)
        _assert_values(result.tolist(), [0.0, 0.0, 50.0, 100.0, 100.0, np.nan])

    def test_banded_return_score(self):
        s = _series([-1.0, 0.0, 2.0, 3.0, 6.25, 9.5, 15.0, np.nan])
        result = scoring.banded_return_score(s, full_until=3.0, zero_at=9.5)
        _assert_values(result.tolist(), [0.0, 100.0, 100.0, 100.0, 50.0, 0.0, 0.0, np.nan])

    def test_oversold_score(self):
        s = _series([-5.0, 0.0, 8.0, 16.0, 30.0, np.nan])
        result = scoring.oversold_score(s, floor=0.0, ceiling=16.0)
        _assert_values(result.tolist(), [100.0, 100.0, 50.0, 0.0, 0.0, np.nan])

    def test_freshness_score(self):
        s = pd.Series([0, 1, 5, 7, None], dtype="Int64")
        result = scoring.freshness_score(s, horizon=5)
        _assert_values(result.tolist(), [100.0, 80.0, 0.0, 0.0, np.nan])

    def test_proximity_score(self):
        s = _series([-1.0, 0.0, 3.0, 6.5, 10.0, 12.0, np.nan])
        result = scoring.proximity_score(s, full_until=3.0, zero_at=10.0)
        _assert_values(result.tolist(), [0.0, 100.0, 100.0, 50.0, 0.0, 0.0, np.nan])

    def test_continuity_score(self):
        s = _series([0, 1, 3, 5, np.nan])
        result = scoring.continuity_score(s, target=3)
        _assert_values(result.tolist(), [0.0, 100.0 / 3.0, 100.0, 100.0, np.nan])

    def test_boolean_score(self):
        s = pd.Series([True, False, pd.NA], dtype="boolean")
        result = scoring.boolean_score(s)
        _assert_values(result.tolist(), [100.0, 0.0, np.nan])


class TestMainScores:
    def test_b1_score_weights_sum(self):
        result = scoring.b1_score(
            max_volume_ratio_30d_in_5d=_series([2.5, 1.0, 1.75]),
            j_value=_series([0.0, 16.0, 8.0]),
            white_above_yellow=pd.Series([True, False, True], dtype="boolean"),
            close_above_yellow=pd.Series([True, False, True], dtype="boolean"),
            close_not_below_previous_close=pd.Series([True, False, True], dtype="boolean"),
        )
        # 全部子项满分：30+25+20+15+10 = 100
        assert result.iloc[0] == pytest.approx(100.0)
        # 全部子项零分：0
        assert result.iloc[1] == pytest.approx(0.0)
        # 中间：30*0.5 + 25*0.5 + 20 + 15 + 10 = 72.5
        assert result.iloc[2] == pytest.approx(72.5)

    def test_brick_score_all_or_nothing(self):
        result = scoring.brick_score(
            green_to_red=pd.Series([True, False], dtype="boolean"),
            red_count=pd.Series([1, 0]),
            strength=_series([2.0 / 3.0, 0.0]),
            close_above_yellow=pd.Series([True, False], dtype="boolean"),
            daily_return_pct=_series([2.0, -1.0]),
            red_target=1,
        )
        assert result.iloc[0] == pytest.approx(100.0)
        # 绿柱日：新鲜度 0、强度 0、价下、连续 0、涨幅负 → 0 分。
        assert result.iloc[1] == pytest.approx(0.0)

    def test_double_up_five_score_known_value(self):
        result = scoring.double_up_five_score(
            days_since_cross=pd.Series([0], dtype="Int64"),
            volume_ratio_ma5=_series([2.5]),
            distance_to_ma5_pct=_series([2.0]),
            daily_return_pct=_series([2.0]),
        )
        assert result.iloc[0] == pytest.approx(100.0)

    def test_nan_input_propagates(self):
        result = scoring.b1_score(
            max_volume_ratio_30d_in_5d=_series([np.nan]),
            j_value=_series([10.0]),
            white_above_yellow=pd.Series([True], dtype="boolean"),
            close_above_yellow=pd.Series([True], dtype="boolean"),
            close_not_below_previous_close=pd.Series([True], dtype="boolean"),
        )
        assert np.isnan(result.iloc[0])


class TestComposite:
    def test_equal_thirds(self):
        result = scoring.composite_score(
            _series([90.0]), _series([60.0]), _series([30.0])
        )
        assert result.iloc[0] == pytest.approx(60.0)

    def test_missing_main_propagates_nan(self):
        result = scoring.composite_score(
            _series([90.0]), _series([np.nan]), _series([30.0])
        )
        assert np.isnan(result.iloc[0])
