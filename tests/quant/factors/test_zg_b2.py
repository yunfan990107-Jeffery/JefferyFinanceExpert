"""严格 B2：五项当日条件 + 此前三日 B1。"""
from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from core.quant.factors import compute_factor_by_ref, resolve
from core.quant.factors import zg_b2 as module
from tests.quant.factors.conftest import make_bars


def _mock_b1(length: int, hit_index: int | None) -> pd.DataFrame:
    entry_hit = pd.Series(False, index=range(length), dtype="boolean")
    if hit_index is not None:
        entry_hit.iloc[hit_index] = True
    return pd.DataFrame(
        {
            "white_above_yellow": pd.Series(
                True, index=range(length), dtype="boolean"
            ),
            "j_value": pd.Series(50.0, index=range(length), dtype=float),
            "entry_hit": entry_hit,
        }
    )


def _qualifying_bars(length: int = 130) -> pd.DataFrame:
    bars = make_bars([10.0] * length, [100.0] * length)
    index = length - 1
    bars.loc[index, ["open", "continuous_open"]] = 10.0
    bars.loc[index, ["close", "continuous_close"]] = 10.4
    bars.loc[index, "pre_close"] = 10.0
    bars.loc[index, ["high", "continuous_high"]] = 10.5
    bars.loc[index, ["low", "continuous_low"]] = 9.9
    bars.loc[index, "volume_shares"] = 150.0
    return bars


def _compute_with_b1(monkeypatch, bars: pd.DataFrame, hit_index: int | None):
    monkeypatch.setattr(
        module,
        "_compute_b1_v2",
        lambda input_bars, params: _mock_b1(len(input_bars), hit_index),
    )
    return compute_factor_by_ref("zg.b2.v1", bars)


def test_b2_is_registered_as_version_one() -> None:
    assert resolve("zg.b2.v1").version == "1.0.0"


@pytest.mark.parametrize("days_ago", [1, 2, 3])
def test_b1_in_previous_three_days_qualifies(monkeypatch, days_ago: int) -> None:
    bars = _qualifying_bars()
    result = _compute_with_b1(monkeypatch, bars, len(bars) - 1 - days_ago)

    assert bool(result.iloc[-1]["b1_in_previous_3"])
    assert bool(result.iloc[-1]["entry_hit"])


@pytest.mark.parametrize("hit_index", [129, 125])
def test_b1_today_or_four_days_ago_does_not_qualify(
    monkeypatch, hit_index: int
) -> None:
    bars = _qualifying_bars()
    result = _compute_with_b1(monkeypatch, bars, hit_index)

    assert not bool(result.iloc[-1]["b1_in_previous_3"])
    assert not bool(result.iloc[-1]["entry_hit"])


def test_entry_hit_is_exact_conjunction_of_six_conditions(monkeypatch) -> None:
    bars = _qualifying_bars()
    result = _compute_with_b1(monkeypatch, bars, len(bars) - 2)
    expected = (
        result["white_above_yellow"].fillna(False)
        & result["j_below_55"].fillna(False)
        & result["rise_at_least_4"].fillna(False)
        & result["volume_expansion_1_5x"].fillna(False)
        & result["upper_shadow_controlled"].fillna(False)
        & result["b1_in_previous_3"].fillna(False)
    ).astype("boolean")

    pd.testing.assert_series_equal(
        result["entry_hit"], expected, check_names=False
    )


def test_volume_boundary_is_inclusive(monkeypatch) -> None:
    bars = _qualifying_bars()
    result = _compute_with_b1(monkeypatch, bars, len(bars) - 2)

    assert result.iloc[-1]["volume_ratio_vs_prior_5"] == pytest.approx(1.5)
    assert bool(result.iloc[-1]["volume_expansion_1_5x"])


def test_upper_shadow_half_boundary_and_zero_range_are_rejected(monkeypatch) -> None:
    bars = _qualifying_bars()
    index = len(bars) - 1
    bars.loc[index, "high"] = 10.6
    bars.loc[index, "low"] = 10.2
    half = _compute_with_b1(monkeypatch, bars, index - 1)
    assert half.iloc[-1]["upper_shadow_ratio"] == pytest.approx(0.5)
    assert not bool(half.iloc[-1]["upper_shadow_controlled"])

    bars.loc[index, ["open", "high", "low", "close"]] = 10.4
    zero_range = _compute_with_b1(monkeypatch, bars, index - 1)
    assert np.isnan(zero_range.iloc[-1]["upper_shadow_ratio"])
    assert not bool(zero_range.iloc[-1]["upper_shadow_controlled"])
