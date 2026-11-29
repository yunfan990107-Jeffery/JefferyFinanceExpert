import pandas as pd
import pytest

from core.quant.context import compute_market_context, compute_market_state
from core.quant.context.models import MarketContextSpec
from core.quant.errors import QuantError


def _row(
    ts_code: str,
    day: int,
    close: float,
    *,
    amount_yuan: float = 1000.0,
    turnover_rate_f: float = 1.0,
    is_tradable: bool = True,
    down_limit: float | None = None,
) -> dict:
    return {
        "ts_code": ts_code,
        "trade_date": pd.Timestamp("2024-01-01") + pd.Timedelta(days=day - 1),
        "continuous_close": close,
        "amount_yuan": amount_yuan,
        "turnover_rate_f": turnover_rate_f,
        "is_tradable": is_tradable,
        "down_limit": down_limit if down_limit is not None else close * 0.9,
        "close": close,
    }


def test_compute_market_state_requires_input_columns():
    bars = pd.DataFrame([_row("000001.SZ", 1, 10.0)]).drop(columns=["down_limit"])

    with pytest.raises(QuantError, match="down_limit"):
        compute_market_state(bars)


def test_compute_market_state_does_not_mutate_input_and_sorts_stably():
    bars = pd.DataFrame(
        [
            _row("B", 2, 20.0),
            _row("A", 1, 10.0),
            _row("B", 1, 10.0),
            _row("A", 2, 11.0),
        ]
    )
    original = bars.copy(deep=True)

    result = compute_market_state(
        bars,
        MarketContextSpec(percentile_window=2, percentile_min_periods=1, min_members=1),
    )

    pd.testing.assert_frame_equal(bars, original)
    assert result["trade_date"].tolist() == sorted(result["trade_date"].tolist())
    assert result.loc[result["trade_date"] == pd.Timestamp("2024-01-02"), "market_daily_return_ew"].iloc[0] == pytest.approx(0.55)


def test_advancer_and_above_ma_ratios_are_hand_calculated():
    rows = []
    closes = {
        "A": [10.0] * 20 + [22.0],
        "B": [10.0] * 20 + [9.0],
        "C": [10.0] * 20 + [10.0],
    }
    for code, series in closes.items():
        for day, close in enumerate(series, start=1):
            rows.append(_row(code, day, close))

    result = compute_market_state(
        pd.DataFrame(rows),
        MarketContextSpec(percentile_window=2, percentile_min_periods=1, min_members=1),
    )
    last = result.iloc[-1]

    assert last["advancer_ratio"] == pytest.approx(1 / 3)
    assert last["above_ma20_ratio"] == pytest.approx(1 / 3)
    assert last["above_ma60_ratio"] != last["above_ma60_ratio"]


def test_stock_rolling_windows_do_not_bleed_between_symbols():
    rows = []
    for day in range(1, 21):
        rows.append(_row("A", day, 10.0))
    for day in range(23, 41):
        rows.append(_row("B", day, 100.0))
    rows.append(_row("B", 41, 101.0))

    result = compute_market_state(
        pd.DataFrame(rows),
        MarketContextSpec(percentile_window=2, percentile_min_periods=1, min_members=1),
    )

    day_41 = result[result["trade_date"] == pd.Timestamp("2024-02-10")].iloc[0]
    assert day_41["above_ma20_ratio"] != day_41["above_ma20_ratio"]
    assert day_41["new_high_20d_minus_new_low_20d_ratio"] != day_41["new_high_20d_minus_new_low_20d_ratio"]


def test_quality_status_large_decline_and_limit_down_ratios():
    bars = pd.DataFrame(
        [
            _row("A", 1, 100.0),
            _row("B", 1, 100.0),
            _row("A", 2, 94.0, down_limit=94.0),
            _row("B", 2, 96.0, down_limit=90.0),
        ]
    )

    result = compute_market_state(bars, MarketContextSpec(percentile_window=2, percentile_min_periods=1, min_members=3))
    last = result.iloc[-1]

    assert last["quality_status"] == "insufficient_members"
    assert last["large_decline_ratio"] == pytest.approx(0.5)
    assert last["limit_down_ratio"] == pytest.approx(0.5)


def test_market_context_spec_accepts_public_contract_keyword_names():
    spec = MarketContextSpec(percentile_min_periods=3, decline_threshold_pct=-4.0)

    assert spec.percentile_min_periods == 3
    assert spec.decline_threshold_pct == -4.0


def test_amount_raw_features_and_percentiles_are_reported():
    rows = []
    for day in range(1, 22):
        rows.append(_row("A", day, 10.0 + day, amount_yuan=day * 100.0))
        rows.append(_row("B", day, 20.0 + day, amount_yuan=day * 200.0))

    result = compute_market_state(
        pd.DataFrame(rows),
        MarketContextSpec(percentile_window=3, percentile_min_periods=2, min_members=1),
    )
    last = result.iloc[-1]

    assert "total_amount_yuan" in result.columns
    assert "amount_5d_mean" in result.columns
    assert "amount_20d_mean" in result.columns
    assert "total_amount_yuan_pct_3d" in result.columns
    assert "amount_5d_mean_pct_3d" in result.columns
    assert "amount_20d_mean_pct_3d" in result.columns
    assert last["total_amount_yuan"] == pytest.approx(6300.0)
    assert last["amount_5d_mean"] == pytest.approx(5700.0)
    assert last["amount_20d_mean"] == pytest.approx(3450.0)
    assert last["amount_ratio_5d_20d"] == pytest.approx(5700.0 / 3450.0)
    assert last["total_amount_yuan_pct_3d"] == pytest.approx(1.0)


def test_future_changes_do_not_affect_all_features_for_past_date():
    rows = [_row(code, day, 10.0 + day) for code in ("A", "B", "C") for day in range(1, 31)]
    base = pd.DataFrame(rows)
    changed = base.copy(deep=True)
    changed.loc[changed["trade_date"] > pd.Timestamp("2024-01-20"), "continuous_close"] *= 100
    changed.loc[changed["trade_date"] > pd.Timestamp("2024-01-20"), "close"] *= 100
    spec = MarketContextSpec(percentile_window=5, percentile_min_periods=2, min_members=1)

    base_result = compute_market_state(base, spec)
    changed_result = compute_market_state(changed, spec)

    base_day = base_result[base_result["trade_date"] == pd.Timestamp("2024-01-20")].reset_index(drop=True)
    changed_day = changed_result[changed_result["trade_date"] == pd.Timestamp("2024-01-20")].reset_index(drop=True)
    pd.testing.assert_frame_equal(base_day, changed_day)


def test_compute_market_context_remains_thin_compatible_alias():
    bars = pd.DataFrame([_row("A", 1, 10.0), _row("A", 2, 11.0)])
    spec = MarketContextSpec(percentile_window=2, percentile_min_periods=1, min_members=1)

    expected = compute_market_state(bars, spec)
    actual = compute_market_context(bars, spec)

    pd.testing.assert_frame_equal(actual, expected)
