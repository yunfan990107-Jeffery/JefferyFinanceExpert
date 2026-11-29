"""结构化 B1 v3：第一波主升后的缩量回踩。"""
from __future__ import annotations

import pandas as pd
import pytest

from core.quant.factors import compute_factor_by_ref, resolve, scoring
from core.quant.factors.zg_b1_v3 import locate_wave
from tests.quant.factors.conftest import make_bars


DEFAULT_WAVE_PARAMS = {
    "peak_lookback": 15,
    "trough_lookback": 20,
    "min_pullback_days": 2,
    "max_pullback_days": 10,
    "min_impulse_days": 5,
    "min_impulse_gain_pct": 12.0,
    "min_up_down_volume_ratio": 1.2,
    "min_up_day_advantage": 1,
    "min_retracement_ratio": 0.15,
    "max_retracement_ratio": 0.50,
    "max_pullback_volume_ratio": 0.70,
    "s1_decline_pct": 3.0,
    "s1_volume_ratio": 1.5,
    "s1_volume_ma_period": 5,
}


def _wave_bars() -> pd.DataFrame:
    closes = [
        10.0,
        10.5,
        10.4,
        11.0,
        11.5,
        12.0,
        12.5,
        12.2,
        12.0,
        11.8,
        11.9,
    ]
    volumes = [100, 160, 50, 180, 200, 220, 240, 120, 100, 80, 70]
    bars = make_bars(closes, volumes)
    bars.loc[10, ["open", "continuous_open"]] = 11.75
    return bars


def test_locate_wave_finds_prior_impulse_and_contracting_pullback() -> None:
    wave = locate_wave(_wave_bars(), 10, DEFAULT_WAVE_PARAMS)

    assert wave is not None
    assert wave.start_position == 0
    assert wave.peak_position == 6
    assert wave.impulse_days == 7
    assert wave.impulse_gain_pct >= 12.0
    assert wave.up_down_volume_ratio > 1.2
    assert wave.up_day_count >= wave.down_day_count + 1
    assert wave.pullback_days == 4
    assert 0.15 <= wave.retracement_ratio <= 0.50
    assert wave.pullback_volume_ratio <= 0.70
    assert wave.pullback_volume_contracting is True
    assert wave.pullback_has_s1 is False


def test_impulse_direction_uses_continuous_prices_not_raw_pre_close() -> None:
    bars = _wave_bars()
    expected = locate_wave(bars, 10, DEFAULT_WAVE_PARAMS)
    bars.loc[:, "pre_close"] = 1_000.0

    actual = locate_wave(bars, 10, DEFAULT_WAVE_PARAMS)

    assert expected is not None and actual is not None
    assert actual.up_day_count == expected.up_day_count
    assert actual.down_day_count == expected.down_day_count
    assert actual.up_down_volume_ratio == pytest.approx(expected.up_down_volume_ratio)


def test_locate_wave_rejects_expanding_pullback_volume() -> None:
    bars = _wave_bars()
    bars.loc[7:10, "volume_shares"] = [180, 210, 240, 270]

    wave = locate_wave(bars, 10, DEFAULT_WAVE_PARAMS)

    assert wave is not None
    assert wave.pullback_volume_contracting is False
    assert wave.pullback_volume_ratio > 0.70


def test_locate_wave_marks_s1_inside_pullback() -> None:
    bars = _wave_bars()
    prior_close = float(bars.loc[7, "close"])
    bars.loc[8, ["open", "continuous_open"]] = prior_close
    bars.loc[8, ["close", "continuous_close"]] = prior_close * 0.96
    bars.loc[8, "pre_close"] = prior_close
    bars.loc[8, "volume_shares"] = 400.0

    wave = locate_wave(bars, 10, DEFAULT_WAVE_PARAMS)

    assert wave is not None
    assert wave.pullback_has_s1 is True


def test_locate_wave_requires_enough_impulse_and_pullback_days() -> None:
    bars = _wave_bars()

    too_long = locate_wave(
        bars,
        10,
        {**DEFAULT_WAVE_PARAMS, "max_pullback_days": 3},
    )
    too_short_impulse = locate_wave(
        bars,
        10,
        {**DEFAULT_WAVE_PARAMS, "min_impulse_days": 8},
    )

    assert too_long is None
    assert too_short_impulse is None


def test_v3_is_registered_without_changing_older_versions() -> None:
    assert resolve("zg.b1.v1").version == "1.0.0"
    assert resolve("zg.b1.v2").version == "2.0.0"
    assert resolve("zg.b1.v3").version == "3.0.1"


def test_entry_hit_is_exact_conjunction_of_base_and_structure() -> None:
    bars = make_bars([10.0] * 130, [100.0] * 130)
    result = compute_factor_by_ref("zg.b1.v3", bars)
    expected = (
        result["strict_hit_4_of_4"].fillna(False)
        & result["small_positive_candle"].fillna(False)
        & result["no_s1_previous_10"].fillna(False)
        & result["impulse_structure_passed"].fillna(False)
        & result["pullback_structure_passed"].fillna(False)
        & result["signal_volume_contracted"].fillna(False)
    )

    pd.testing.assert_series_equal(
        result["entry_hit"].astype(bool),
        expected.astype(bool),
        check_names=False,
    )


def test_structure_score_is_bounded_for_known_wave_values() -> None:
    score = scoring.b1_v3_score(
        impulse_gain_pct=pd.Series([12.0, 20.0, 30.0]),
        peak_recency_days=pd.Series([2, 5, 10]),
        up_down_volume_ratio=pd.Series([1.2, 1.8, 3.0]),
        pullback_volume_ratio=pd.Series([0.70, 0.50, 0.30]),
        retracement_ratio=pd.Series([0.15, 0.325, 0.50]),
        j_value=pd.Series([15.0, 8.0, 0.0]),
    )

    assert score.notna().all()
    assert ((score >= 0.0) & (score <= 100.0)).all()
