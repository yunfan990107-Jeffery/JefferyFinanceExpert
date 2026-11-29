"""double_up_five.py：双上五 v1 信号语义与已知答案。"""
from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from core.quant.factors import compute_factor_by_ref
from tests.quant.factors.conftest import make_bars, random_walk_bars


def _compute(bars, params=None):
    return compute_factor_by_ref("price_volume.double_up_five.v1", bars, params)


def _bars_with(closes, volumes):
    return make_bars(closes, volumes)


class TestHitSemantics:
    def test_rolling_state_never_leaks_between_stocks(self):
        first = make_bars(
            [8.0] * 5 + [10.0, 10.0],
            [100.0] * 5 + [300.0, 300.0],
            ts_code="600000.SH",
        )
        second = make_bars(
            [20.0, 20.0, 20.0],
            [1_000.0, 1_000.0, 1_000.0],
            ts_code="000001.SZ",
        )
        bars = pd.concat([first, second], ignore_index=True)

        result = _compute(bars)
        second_rows = result.loc[result["ts_code"] == "000001.SZ"]

        assert second_rows["close_above_ma5"].isna().all()
        assert second_rows["crossed_ma5_within_5d"].isna().all()
        assert second_rows["days_since_cross"].isna().all()
        assert second_rows["hit"].isna().all()

    def test_hit_requires_all_three_conditions(self):
        # 收盘价在 10 附近横盘 6 日后于第 6 日（索引 5）上穿 MA5：
        # ma5[5] = (8+8+8+8+9)/5 = 8.2，close=10 上穿且站稳；当日量 300 > 5 日均量。
        closes = [8.0, 8.0, 8.0, 8.0, 8.0, 9.0, 10.0, 10.0, 10.0, 10.0, 10.0]
        volumes = [100.0] * 5 + [100.0, 300.0] + [100.0] * 4
        bars = _bars_with(closes, volumes)
        result = _compute(bars)

        # 索引 5：close 9 > ma5 8.2？(8+8+8+8+9)/5=8.2 → 是，且前日 8 <= 8 → 上穿。
        assert bool(result["crossed_ma5_today"].iloc[5])
        assert bool(result["crossed_ma5_within_5d"].iloc[5])
        assert result["days_since_cross"].iloc[5] == 0
        assert result["days_since_cross"].iloc[9] == 4
        # 第 11 日（索引 10）距上穿 5 日，已超出“近 5 日”窗口。
        assert pd.isna(result["days_since_cross"].iloc[10])
        assert not bool(result["crossed_ma5_within_5d"].iloc[10])
        # 量条件：索引 6 当日量 300 > 均量 (100*5+300)/5? ma5[6]=(100+100+100+100+100)/5=100 → 通过。
        assert bool(result["volume_above_ma5"].iloc[6])
        assert bool(result["hit"].iloc[6])
        # 索引 7 起当日量回落到 100，均量抬升 → 不命中。
        assert not bool(result["hit"].iloc[7])

    def test_no_hit_when_below_ma5(self):
        # 上穿后跌破 MA5：close 大幅回落。
        closes = [8.0] * 5 + [10.0, 10.0, 7.0, 7.0, 7.0, 7.0, 7.0]
        volumes = [100.0] * 5 + [300.0, 300.0] + [100.0] * 5
        bars = _bars_with(closes, volumes)
        result = _compute(bars)
        # 索引 6 仍站稳；索引 7 收盘 7 跌破 MA5 → close_above_ma5 False。
        assert bool(result["close_above_ma5"].iloc[6])
        assert not bool(result["close_above_ma5"].iloc[7])
        assert not bool(result["hit"].iloc[7])

    def test_no_hit_without_volume(self):
        closes = [8.0] * 5 + [9.0, 10.0, 10.0, 10.0, 10.0, 10.0]
        volumes = [100.0] * 11  # 量与均量持平 → 不大于
        bars = _bars_with(closes, volumes)
        result = _compute(bars)
        assert bool(result["crossed_ma5_within_5d"].iloc[5])
        assert not bool(result["volume_above_ma5"].iloc[5])
        assert not bool(result["hit"].iloc[5])

    def test_cross_outside_window_is_null(self):
        closes = [8.0] * 5 + [10.0] + [10.0] * 10
        volumes = [100.0] * 6 + [300.0] * 10
        bars = _bars_with(closes, volumes)
        result = _compute(bars)
        # 上穿发生在索引 5；索引 10 起超出 5 日窗口（窗口含当日及前 4 日）。
        assert bool(result["crossed_ma5_within_5d"].iloc[9])
        assert not bool(result["crossed_ma5_within_5d"].iloc[10])
        assert pd.isna(result["days_since_cross"].iloc[10])

    def test_warmup_nulls_not_false(self):
        bars = make_bars([10.0] * 3)
        result = _compute(bars)
        # 前 4 行 MA5 未知：close_above_ma5 为 NA 而非 False。
        assert result["close_above_ma5"].isna().all()
        assert result["crossed_ma5_within_5d"].isna().all()


class TestColumns:
    def test_declared_columns_present(self):
        from core.quant.factors import resolve

        definition = resolve("price_volume.double_up_five.v1")
        bars = random_walk_bars(4, 60)
        result = _compute(bars)
        assert list(result.columns[2:]) == [c.name for c in definition.output_columns]

    def test_distance_and_ratio_values(self):
        closes = [8.0] * 5 + [9.0, 10.0]
        volumes = [100.0] * 5 + [200.0, 400.0]
        bars = _bars_with(closes, volumes)
        result = _compute(bars)
        # ma5[6] = (8+8+8+9+10)/5 = 8.6
        assert result["distance_to_ma5_pct"].iloc[6] == pytest.approx(
            (10.0 - 8.6) / 8.6 * 100.0
        )
        # volume_ma5 含当日：mean(100,100,100,200,400) = 180。
        assert result["volume_ma5"].iloc[6] == pytest.approx(180.0)
        assert result["volume_ratio_ma5"].iloc[6] == pytest.approx(400.0 / 180.0)
        # 日涨幅：10 / 9 - 1 ≈ 11.11%。
        assert result["daily_return_pct"].iloc[6] == pytest.approx(100.0 / 9.0)

    def test_score_in_range(self):
        bars = random_walk_bars(23, 200)
        score = _compute(bars)["score_0_100"]
        finite = score.dropna()
        assert ((finite >= 0.0) & (finite <= 100.0)).all()
