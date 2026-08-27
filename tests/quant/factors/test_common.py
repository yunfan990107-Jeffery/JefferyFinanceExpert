"""common.py 公共因子：已知答案 + 与旧 zg_indicators 的黄金样本。"""
from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from core.quant.factors import compute_factor_by_ref, resolve
from tests.quant.factors.conftest import make_bars, random_walk_bars


def _compute(name, bars, params=None):
    return compute_factor_by_ref(name, bars, params)


class TestMa:
    def test_known_answer(self):
        bars = make_bars([1, 2, 3, 4, 5, 6])
        result = _compute("price.ma", bars, {"period": 3})
        assert result["ma"].isna().sum() == 2
        assert result["ma"].iloc[-1] == pytest.approx((4 + 5 + 6) / 3)

    def test_uses_continuous_price(self):
        raw = [10.0, 11.0, 12.0, 13.0]
        bars = make_bars(raw, adj_factor=2.0)
        result = _compute("price.ma", bars, {"period": 2})
        # 连续价 = 原始价 × 2 → [20,22,24,26]，MA2 = 25。
        assert result["ma"].iloc[-1] == pytest.approx(25.0)


class TestReturn:
    def test_daily_and_n_day(self):
        bars = make_bars([100.0, 110.0, 99.0, 105.0])
        result = _compute("price.return", bars, {"n": 3})
        assert result["daily_return_pct"].iloc[1] == pytest.approx(10.0)
        assert result["daily_return_pct"].iloc[2] == pytest.approx(-10.0)
        # 3 日涨幅：105 / 100 - 1 = 5%。
        assert result["return_n_pct"].iloc[-1] == pytest.approx(5.0)


class TestVolume:
    def test_volume_ma_and_ratio(self):
        bars = make_bars(
            [10.0] * 6,
            volumes=[100, 100, 100, 100, 100, 300],
        )
        ma = _compute("volume.ma", bars, {"period": 5})
        ratio = _compute("volume.ratio", bars, {"period": 5})
        assert ma["volume_ma"].iloc[-1] == pytest.approx(140.0)
        assert ratio["volume_ratio"].iloc[-1] == pytest.approx(300.0 / 140.0)
        assert ratio["volume_ratio"].isna().sum() == 4


class TestLimitUp:
    def test_limit_up_detection(self):
        bars = make_bars([10.0, 10.5, 11.0, 11.5])
        # 第 2 天收盘正好等于涨停价。
        bars.loc[1, "close"] = bars.loc[1, "up_limit"]
        result = _compute("price.limit_up", bars, {"n": 3})
        assert not bool(result["is_limit_up_today"].iloc[0])
        assert bool(result["is_limit_up_today"].iloc[1])
        # 近 3 日内（含今天）出现过涨停。
        assert bool(result["limit_up_within_n_days"].iloc[1])
        assert bool(result["limit_up_within_n_days"].iloc[3])


class TestMaCross:
    def test_cross_and_distance(self):
        closes = [10, 10, 10, 10, 9, 11, 12, 13]
        bars = make_bars(closes)
        result = _compute("price.ma_cross", bars, {"period": 5})

        # ma5 前 4 行 NaN；ma5[4]=9.8、ma5[5]=10（窗口含当日）。
        assert result["close_above_ma"].iloc[:4].isna().all()
        assert bool(result["close_above_ma"].iloc[5])
        # 第 5 天收盘 9 < ma5[4]=9.8 → 在下方；第 6 天收盘 11 > ma5[5]=10 且前日 9 <= 9.8 → 上穿。
        assert not bool(result["close_above_ma"].iloc[4])
        assert bool(result["crossed_up_today"].iloc[5])
        assert not bool(result["crossed_up_today"].iloc[6])
        assert result["days_since_cross_up"].iloc[6] == 1
        assert result["days_since_cross_up"].iloc[7] == 2
        # days_since_cross_up 在窗口早期无上穿时为 NA。
        assert result["days_since_cross_up"].iloc[5] == 0
        assert pd.isna(result["days_since_cross_up"].iloc[4])
        # ma5[5] = mean(10,10,10,9,11) = 10 → 距离 = (11-10)/10*100 = 10%。
        assert result["distance_to_ma_pct"].iloc[5] == pytest.approx(10.0)

    def test_crossed_down(self):
        closes = [10, 11, 12, 13, 14, 10, 9]
        bars = make_bars(closes)
        result = _compute("price.ma_cross", bars, {"period": 5})
        # ma5[5]=(10+11+12+13+14)/5=12，收盘 10 下穿（前一日 14 >= ma5[4]=12）。
        assert bool(result["crossed_down_today"].iloc[5])


class TestDualLineGolden:
    def test_matches_legacy_implementation(self):
        from core.zg_indicators import white_line, yellow_line

        for seed in (1, 7, 42):
            bars = random_walk_bars(seed, 250)
            result = _compute("zg.dual_line", bars)
            close = bars["continuous_close"]
            pd.testing.assert_series_equal(
                result["white_line"], white_line(close), check_names=False
            )
            pd.testing.assert_series_equal(
                result["yellow_line"], yellow_line(close), check_names=False
            )
            assert bool(result["white_above_yellow"].iloc[-1]) == (
                float(white_line(close).iloc[-1]) > float(yellow_line(close).iloc[-1])
            )


class TestKdjGolden:
    def test_matches_legacy_implementation(self):
        from core.zg_indicators import calc_kdj

        for seed in (3, 11, 99):
            bars = random_walk_bars(seed, 200)
            result = _compute("zg.kdj", bars)
            legacy = calc_kdj(
                bars["continuous_high"], bars["continuous_low"], bars["continuous_close"]
            )
            pd.testing.assert_series_equal(
                result["k_value"], legacy["K"], check_names=False
            )
            pd.testing.assert_series_equal(
                result["d_value"], legacy["D"], check_names=False
            )
            pd.testing.assert_series_equal(
                result["j_value"], legacy["J"], check_names=False
            )


class TestTurnover:
    def test_with_optional_column(self):
        bars = make_bars([10.0] * 7)
        bars["turnover_rate"] = [1.0, 2.0, 3.0, 4.0, 5.0, 6.0, 7.0]
        result = _compute("volume.turnover", bars, {"period": 5})
        assert result["turnover_ma"].iloc[-1] == pytest.approx(5.0)
        assert result["turnover_rate"].iloc[-1] == pytest.approx(7.0)

    def test_missing_column_outputs_null_not_false(self):
        bars = make_bars([10.0] * 7)
        result = _compute("volume.turnover", bars, {"period": 5})
        assert result["turnover_rate"].isna().all()
        assert result["turnover_ma"].isna().all()
