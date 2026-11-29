"""黄金样本：新因子与现有 core/zg_screen.py、core/zg_indicators.py 逐列比对。"""
from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from core.quant.factors import compute_factor_by_ref
from tests.quant.factors.conftest import make_bars, random_walk_bars


class TestB1GoldenAgainstLegacyScreen:
    def test_last_row_checks_match_screen_b1(self):
        """逐项复刻 screen_B1 最后一行判定（旧函数不返回 checks，逻辑取自其源码）。"""
        from core.zg_indicators import calc_kdj, white_line, yellow_line
        from core.zg_config import B1_J_THRESHOLD

        for seed in (1, 9, 42, 108, 2024):
            walk = random_walk_bars(seed, 180)
            # 注入一次倍量，增加非平凡样本覆盖。
            volumes = walk["volume_shares"].to_numpy(copy=True)
            volumes[-3] = volumes[:-3].mean() * 3.0
            bars = make_bars(walk["close"].tolist(), volumes)

            c = bars["close"].astype(float)
            v = bars["volume_shares"].astype(float)
            L = len(bars) - 1
            wl = float(white_line(c).iloc[L])
            yl = float(yellow_line(c).iloc[L])
            j = float(calc_kdj(bars["high"], bars["low"], c)["J"].iloc[L])
            avg30 = v.rolling(30, min_periods=1).mean().replace(0, float("nan"))
            vol_spike = bool((v / avg30).iloc[-5:].dropna().ge(2.4).any())
            close_v, prev_close_v = float(c.iloc[L]), float(c.iloc[L - 1])

            legacy_checks = [
                wl > yl,
                j < B1_J_THRESHOLD,
                close_v > yl,
                vol_spike,
                close_v >= prev_close_v,
            ]
            legacy_passed = sum(legacy_checks)

            new = compute_factor_by_ref("zg.b1.v1", bars).iloc[-1]
            assert bool(new["white_above_yellow"]) == legacy_checks[0], seed
            assert bool(new["j_below_16"]) == legacy_checks[1], seed
            assert bool(new["close_above_yellow"]) == legacy_checks[2], seed
            assert bool(new["volume_spike_2_4x"]) == legacy_checks[3], seed
            assert bool(new["close_not_below_previous_close"]) == legacy_checks[4], seed
            assert int(new["passed_count"]) == legacy_passed, seed
            assert bool(new["compat_hit_4_of_5"]) == (legacy_passed >= 4), seed


class TestDoubleUpFiveGoldenAgainstLegacyScreen:
    def test_hard_conditions_match_screen_double_up_five(self):
        """逐项复刻旧 screen_DoubleUpFive 的三个硬条件（旧代码含已废弃的市值/换手硬条件，不参与比对）。"""
        for seed in (3, 15, 66, 512):
            bars = random_walk_bars(seed, 80)
            close = bars["close"].astype(float)
            volume = bars["volume_shares"].astype(float)

            ma5 = close.rolling(5).mean()
            crossed_ma5 = (close > ma5) & (close.shift(1) <= ma5.shift(1))
            legacy_crossed = bool(crossed_ma5.tail(5).any())
            legacy_above = bool(close.iloc[-1] > ma5.iloc[-1])
            legacy_volume = bool(
                volume.iloc[-1] > volume.rolling(5).mean().iloc[-1]
            )

            new = compute_factor_by_ref(
                "price_volume.double_up_five.v1", bars
            ).iloc[-1]

            assert bool(new["crossed_ma5_within_5d"]) == legacy_crossed, seed
            assert bool(new["close_above_ma5"]) == legacy_above, seed
            assert bool(new["volume_above_ma5"]) == legacy_volume, seed


class TestBrickGoldenAgainstLegacySignal:
    def test_last_row_signal_matches_brick_signal(self):
        from core.zg_indicators import brick_signal, yellow_line

        for seed in (5, 23, 88):
            bars = random_walk_bars(seed, 200)
            new = compute_factor_by_ref("zg.brick.v1", bars).iloc[-1]
            yl_value = float(yellow_line(bars["continuous_close"]).iloc[-1])
            legacy = brick_signal(
                bars["continuous_high"],
                bars["continuous_low"],
                bars["continuous_close"],
                yl_value,
            )
            assert bool(new["green_to_red"]) == legacy["g2r"], seed
            assert bool(new["close_above_yellow"]) == legacy["above_yl"], seed
            assert bool(new["basic_entry_signal"]) == legacy["signal"], seed
            assert bool(new["strong_entry_signal"]) == legacy["strong"], seed
            assert float(new["strength"]) == pytest.approx(legacy["strength"], abs=1e-4), seed
