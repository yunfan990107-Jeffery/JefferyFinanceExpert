"""Characterize frozen legacy brick behavior; no production rule changes.

These tests document existing semantics, not newly profitable trading rules.
"""
import numpy as np
import pandas as pd
import pytest

from core.quant.engine.portfolio import Position
from core.quant.factors import compute_factor_by_ref
from core.quant.factors.scoring import banded_return_score
from core.quant.factors.zg_brick import _compute_brick_core
from core.quant.strategy.zg_exit import ZGExitRules
from tests.quant.factors.conftest import make_bars, random_walk_bars


def test_first_red_after_zero_plateau_has_zero_strength():
    close = pd.Series([10.0] * 120 + [12.0])
    result = _compute_brick_core(close, close, close, 4, 4, 6, 4.0)
    assert result.iloc[-2].brick_value == 0
    assert result.iloc[-1].brick_value > 0
    assert bool(result.iloc[-1].green_to_red)
    assert result.iloc[-1].strength == 0


def test_flat_brick_is_classified_as_green():
    close = pd.Series([10.0] * 120)
    result = _compute_brick_core(close, close, close, 4, 4, 6, 4.0)
    assert (result.brick_value == 0).all()
    assert not result.is_red.any()
    assert result.iloc[-1].green_count == len(close)


def test_factor_does_not_automatically_mask_incomplete_yellow_history():
    result = compute_factor_by_ref("zg.brick.v1", make_bars([10.0] * 5 + [12.0]))
    # min_lookback is metadata; rolling MA min_periods=1 still produces a signal.
    assert len(result) < 114
    assert bool(result.iloc[-1].basic_entry_signal)


@pytest.mark.parametrize("seed", [2, 13, 77])
def test_strong_signal_score_varies_only_with_return_band(seed):
    bars = random_walk_bars(seed, 2000)
    result = compute_factor_by_ref("zg.brick.v1", bars)
    mask = result["strong_entry_signal"].fillna(False)
    assert mask.sum() > 10
    assert (result.loc[mask, "red_count"] == 1).all()
    # 30 freshness + 30 capped strength + 20 yellow + 10 * (1/3).
    fixed = 30.0 + 30.0 + 20.0 + 10.0 / 3.0
    expected = fixed + 0.1 * banded_return_score(
        bars.continuous_close.pct_change(fill_method=None) * 100.0
    )
    np.testing.assert_allclose(
        result.loc[mask, "score_0_100"], expected.loc[mask],
        rtol=0, atol=1e-10,
    )


def test_oscillator_is_invariant_to_constant_price_scaling():
    bars = random_walk_bars(42, 400)
    scaled = bars.copy()
    for field in ("continuous_open", "continuous_high", "continuous_low", "continuous_close"):
        scaled[field] *= 7
    first = compute_factor_by_ref("zg.brick.v1", bars)
    second = compute_factor_by_ref("zg.brick.v1", scaled)
    np.testing.assert_allclose(
        first["brick_value"], second["brick_value"],
        rtol=0, atol=1e-10, equal_nan=True,
    )
    pd.testing.assert_series_equal(
        first["green_to_red"], second["green_to_red"]
    )


def test_legacy_exit_ignores_buy_day_green_even_if_it_recovers_next_day():
    bars = make_bars([10.0] * 30)
    signals = bars[["ts_code", "trade_date"]].copy()
    signals["zg.brick.v1.is_red"] = True
    signals["zg.brick.v1.red_to_green"] = False
    signals.loc[28, "zg.brick.v1.is_red"] = False
    signals.loc[28, "zg.brick.v1.red_to_green"] = True
    position = Position(
        shares=1000, cost_amount=10_000, last_buy_date=bars.iloc[28].trade_date
    )
    rules = ZGExitRules("zg_brick_ultrashort_v2", signals, bars)
    assert rules.should_exit("600000.SH", bars.iloc[28].trade_date, position, bars.iloc[28]) is None
    assert rules.should_exit("600000.SH", bars.iloc[29].trade_date, position, bars.iloc[29]) is None
