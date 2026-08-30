"""B1 v2：缩量小阳线与最近 10 日无 S1 入场过滤。"""
from __future__ import annotations

import pandas as pd

from core.quant.factors import compute_factor_by_ref, resolve
from tests.quant.factors.conftest import make_bars, random_walk_bars


def _compute(bars: pd.DataFrame) -> pd.DataFrame:
    return compute_factor_by_ref("zg.b1.v2", bars)


def _mark_s1(bars: pd.DataFrame, index: int, decline_pct: float = 3.0) -> None:
    previous_close = float(bars.loc[index, "pre_close"])
    close = previous_close * (1.0 - decline_pct / 100.0)
    bars.loc[index, ["close", "continuous_close"]] = close
    bars.loc[index, ["open", "continuous_open"]] = previous_close
    prior_average = float(bars.loc[index - 5 : index - 1, "volume_shares"].mean())
    bars.loc[index, "volume_shares"] = prior_average * 1.6


def test_v2_is_registered_without_changing_v1() -> None:
    assert resolve("zg.b1.v1").version == "1.0.0"
    assert resolve("zg.b1.v2").version == "2.0.0"


def test_small_positive_candle_allows_three_percent_and_rejects_larger_body() -> None:
    bars = make_bars([10.0] * 130, [100.0] * 129 + [90.0])
    bars.loc[129, ["open", "continuous_open"]] = 10.0 / 1.03
    boundary = _compute(bars)
    assert bool(boundary.loc[129, "small_positive_candle"])

    bars.loc[129, ["open", "continuous_open"]] = 10.0 / 1.031
    too_large = _compute(bars)
    assert not bool(too_large.loc[129, "small_positive_candle"])


def test_volume_must_contract_from_previous_trading_day() -> None:
    bars = make_bars([10.0] * 130, [100.0] * 129 + [99.0])
    assert bool(_compute(bars).loc[129, "volume_contracts"])

    bars.loc[129, "volume_shares"] = 100.0
    assert not bool(_compute(bars).loc[129, "volume_contracts"])


def test_s1_in_previous_ten_days_blocks_but_eleventh_day_does_not() -> None:
    blocked = make_bars([10.0] * 131, [100.0] * 130 + [90.0])
    _mark_s1(blocked, 120)
    blocked_result = _compute(blocked)
    assert bool(blocked_result.loc[120, "s1_signal"])
    assert not bool(blocked_result.loc[130, "no_s1_previous_10"])

    allowed = make_bars([10.0] * 131, [100.0] * 130 + [90.0])
    _mark_s1(allowed, 119)
    allowed_result = _compute(allowed)
    assert bool(allowed_result.loc[119, "s1_signal"])
    assert bool(allowed_result.loc[130, "no_s1_previous_10"])


def test_entry_hit_is_exact_conjunction_of_base_and_new_filters() -> None:
    result = _compute(random_walk_bars(91, 260))
    expected = (
        result["strict_hit_4_of_4"].fillna(False)
        & result["small_positive_candle"].fillna(False)
        & result["volume_contracts"].fillna(False)
        & result["no_s1_previous_10"].fillna(False)
    )
    pd.testing.assert_series_equal(
        result["entry_hit"].astype(bool),
        expected.astype(bool),
        check_names=False,
    )

