"""独立双上五 v2：当日放量真上穿 MA5 的反转语义。"""
from __future__ import annotations

import pandas as pd
import pytest

from core.quant.factors import compute_factor_by_ref
from tests.quant.factors.conftest import make_bars


def _qualifying_bars(extra_above_days: int = 0) -> pd.DataFrame:
    closes = [10.0, 10.0, 10.0, 10.0, 10.0, 9.8, 10.2]
    volumes = [100.0, 100.0, 100.0, 100.0, 100.0, 100.0, 130.0]
    if extra_above_days:
        closes.extend([10.25 + index * 0.03 for index in range(extra_above_days)])
        volumes.extend([140.0] * extra_above_days)
    bars = make_bars(closes, volumes)
    bars.loc[6, ["open", "continuous_open"]] = 9.9
    bars.loc[6, ["high", "continuous_high"]] = 10.25
    bars.loc[6, ["low", "continuous_low"]] = 9.85
    return bars


def _compute(bars: pd.DataFrame, params=None) -> pd.DataFrame:
    return compute_factor_by_ref("price_volume.double_up_five.v2", bars, params)


def test_requires_today_cross_and_volume_above_prior_five() -> None:
    result = _compute(_qualifying_bars())
    row = result.iloc[6]

    assert bool(row["crossed_ma5_today"])
    assert row["volume_ma5_prior"] == pytest.approx(100.0)
    assert row["volume_ratio_vs_prior_5"] == pytest.approx(1.3)
    assert bool(row["entry_hit"])


def test_rejects_a_cross_that_is_not_fresh_today() -> None:
    result = _compute(_qualifying_bars(extra_above_days=2))

    assert bool(result.loc[6, "entry_hit"])
    assert not bool(result.loc[7, "crossed_ma5_today"])
    assert not bool(result.loc[7, "entry_hit"])
    assert not bool(result.loc[8, "entry_hit"])


def test_rejects_long_upper_shadow_and_weak_close() -> None:
    bars = _qualifying_bars()
    bars.loc[6, ["high", "continuous_high"]] = 11.5

    row = _compute(bars).iloc[6]

    assert row["close_location_value"] < 0.70
    assert row["upper_shadow_ratio"] > 0.30
    assert not bool(row["entry_hit"])


def test_rejects_volume_equal_to_prior_five_average() -> None:
    bars = _qualifying_bars()
    bars.loc[6, "volume_shares"] = 100.0

    row = _compute(bars).iloc[6]

    assert row["volume_ratio_vs_prior_5"] == pytest.approx(1.0)
    assert not bool(row["volume_expansion"])
    assert not bool(row["entry_hit"])


@pytest.mark.parametrize("return_pct", [0.99, 5.01])
def test_rejects_return_outside_reversal_band(return_pct: float) -> None:
    bars = _qualifying_bars()
    close = float(bars.loc[5, "close"]) * (1.0 + return_pct / 100.0)
    bars.loc[6, ["close", "continuous_close"]] = close
    bars.loc[6, ["open", "continuous_open"]] = min(9.9, close - 0.01)
    bars.loc[6, ["high", "continuous_high"]] = close + 0.02
    bars.loc[6, ["low", "continuous_low"]] = 9.82

    assert not bool(_compute(bars).iloc[6]["entry_hit"])


def test_zero_range_and_warmup_never_hit() -> None:
    bars = make_bars([10.0] * 6, [100.0] * 6)
    bars.loc[5, ["open", "high", "low", "close"]] = 10.0
    bars.loc[5, [
        "continuous_open",
        "continuous_high",
        "continuous_low",
        "continuous_close",
    ]] = 10.0

    result = _compute(bars)

    assert not result["entry_hit"].fillna(False).any()
    assert result["volume_ma5_prior"].iloc[:5].isna().all()


def test_score_is_bounded() -> None:
    score = _compute(_qualifying_bars(extra_above_days=2))["score_0_100"].dropna()

    assert ((score >= 0.0) & (score <= 100.0)).all()
