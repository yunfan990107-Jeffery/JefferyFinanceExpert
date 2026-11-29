from __future__ import annotations

from datetime import date, timedelta

import pandas as pd
import pytest

from core.quant.research.forward_returns import (
    build_forward_events,
    mark_independent_events,
    passes_forward_gate,
    summarize_event_group,
)


def _bars() -> pd.DataFrame:
    days = [date(2024, 1, 2) + timedelta(days=index) for index in range(6)]
    return pd.DataFrame(
        {
            "ts_code": ["600000.SH"] * 6,
            "trade_date": days,
            "continuous_open": [99.0, 102.0, 103.0, 104.0, 101.0, 100.0],
            "continuous_high": [101.0, 105.0, 104.5, 106.0, 102.0, 101.0],
            "continuous_low": [98.0, 98.0, 100.0, 103.0, 96.0, 99.0],
            "continuous_close": [100.0, 103.0, 104.0, 105.0, 101.0, 100.0],
            "is_tradable": [True] * 6,
            "is_entry_eligible": [True] * 6,
            "signal": [True, False, False, False, False, False],
            "score": [80.0, 0.0, 0.0, 0.0, 0.0, 0.0],
        }
    )


def _event_value(events: pd.DataFrame, *, basis: str, horizon: int) -> pd.Series:
    return events.loc[
        (events["price_basis"] == basis) & (events["horizon"] == horizon)
    ].iloc[0]


def test_build_forward_events_uses_distinct_close_and_next_open_bases() -> None:
    events = build_forward_events(
        _bars(), signal_column="signal", score_column="score", horizons=(1, 3)
    )

    close_h1 = _event_value(events, basis="signal_close", horizon=1)
    open_h1 = _event_value(events, basis="next_open", horizon=1)

    assert close_h1["return_pct"] == pytest.approx(3.0)
    assert open_h1["return_pct"] == pytest.approx(100.0 * (103.0 / 102.0 - 1.0))
    assert _event_value(
        events, basis="signal_close", horizon=3
    )["return_pct"] == pytest.approx(5.0)
    assert close_h1["signal_score"] == 80.0


def test_next_open_skips_an_ineligible_bar() -> None:
    bars = _bars()
    bars.loc[1, ["is_tradable", "is_entry_eligible"]] = False

    events = build_forward_events(bars, signal_column="signal", horizons=(1,))
    row = _event_value(events, basis="next_open", horizon=1)

    assert row["entry_date"] == bars.loc[2, "trade_date"]
    assert row["entry_price"] == pytest.approx(103.0)
    assert row["target_date"] == bars.loc[2, "trade_date"]


def test_forward_path_calculates_excursions_and_first_touch() -> None:
    events = build_forward_events(_bars(), signal_column="signal", horizons=(3,))
    row = _event_value(events, basis="signal_close", horizon=3)

    assert row["mfe_pct"] == pytest.approx(6.0)
    assert row["mae_pct"] == pytest.approx(-2.0)
    assert row["first_touch_3pct"] == "profit_first"


def test_first_touch_reports_same_bar_ambiguity() -> None:
    bars = _bars()
    bars.loc[1, ["continuous_high", "continuous_low"]] = [104.0, 96.0]

    row = _event_value(
        build_forward_events(bars, signal_column="signal", horizons=(1,)),
        basis="signal_close",
        horizon=1,
    )

    assert row["first_touch_3pct"] == "ambiguous_same_bar"


def test_first_touch_reports_profit_loss_and_neither() -> None:
    bars = _bars()
    bars.loc[1:3, "continuous_low"] = [99.0, 96.0, 95.0]
    bars.loc[1:3, "continuous_high"] = [104.0, 105.0, 106.0]
    assert _event_value(
        build_forward_events(bars, signal_column="signal", horizons=(3,)),
        basis="signal_close",
        horizon=3,
    )["first_touch_3pct"] == "profit_first"

    bars.loc[1:3, "continuous_high"] = [102.0, 104.0, 106.0]
    bars.loc[1:3, "continuous_low"] = [96.0, 95.0, 94.0]
    assert _event_value(
        build_forward_events(bars, signal_column="signal", horizons=(3,)),
        basis="signal_close",
        horizon=3,
    )["first_touch_3pct"] == "loss_first"

    bars.loc[1:3, "continuous_high"] = [102.0, 102.0, 102.0]
    bars.loc[1:3, "continuous_low"] = [98.0, 98.0, 98.0]
    assert _event_value(
        build_forward_events(bars, signal_column="signal", horizons=(3,)),
        basis="signal_close",
        horizon=3,
    )["first_touch_3pct"] == "neither"


def test_incomplete_horizon_is_excluded_instead_of_zero_filled() -> None:
    bars = _bars()
    bars["signal"] = [False, False, False, False, True, False]

    events = build_forward_events(bars, signal_column="signal", horizons=(1, 3))

    assert set(events["horizon"]) == {1}
    assert not (events["return_pct"] == 0.0).all()


def test_forward_labels_never_cross_stock_boundaries() -> None:
    bars = pd.concat(
        [
            _bars().iloc[:2],
            _bars().iloc[:2].assign(
                ts_code="000001.SZ",
                continuous_open=[199.0, 200.0],
                continuous_high=[201.0, 202.0],
                continuous_low=[198.0, 199.0],
                continuous_close=[200.0, 202.0],
                signal=[False, False],
            ),
        ],
        ignore_index=True,
    )

    events = build_forward_events(bars, signal_column="signal", horizons=(1,))

    assert set(events["ts_code"]) == {"600000.SH"}
    assert _event_value(
        events, basis="signal_close", horizon=1
    )["return_pct"] == pytest.approx(3.0)


def test_forward_events_can_select_one_basis_and_carry_metadata() -> None:
    bars = _bars()
    bars["feature"] = [1.25, 0.0, 0.0, 0.0, 0.0, 0.0]

    events = build_forward_events(
        bars,
        signal_column="signal",
        horizons=(1,),
        price_bases=("next_open",),
        metadata_columns=("feature",),
    )

    assert events["price_basis"].tolist() == ["next_open"]
    assert events["feature"].tolist() == [1.25]


def test_mark_independent_events_uses_stock_trading_positions() -> None:
    signals = pd.DataFrame(
        {
            "ts_code": ["600000.SH"] * 4 + ["000001.SZ"],
            "signal_date": [date(2024, 1, day) for day in (5, 8, 25, 26, 5)],
            "stock_trade_position": [5, 8, 25, 26, 5],
        }
    )

    mask = mark_independent_events(signals, cooldown_trading_days=20)

    assert mask.tolist() == [True, False, True, False, True]


def test_summarize_event_group_uses_return_distribution() -> None:
    rows = pd.DataFrame(
        {
            "return_pct": [10.0, -5.0, 0.0, 20.0],
            "mfe_pct": [12.0, 2.0, 1.0, 25.0],
            "mae_pct": [-1.0, -7.0, -2.0, -3.0],
            "first_touch_3pct": [
                "profit_first",
                "loss_first",
                "neither",
                "profit_first",
            ],
        }
    )

    metrics = summarize_event_group(rows)

    assert metrics["observation_count"] == 4
    assert metrics["win_rate"] == 0.5
    assert 0.0 < metrics["win_rate_lower_bound"] < 0.5
    assert metrics["average_return_pct"] == pytest.approx(6.25)
    assert metrics["median_return_pct"] == pytest.approx(5.0)
    assert metrics["return_q25_pct"] == pytest.approx(-1.25)
    assert metrics["return_q75_pct"] == pytest.approx(12.5)
    assert metrics["profit_factor"] == pytest.approx(6.0)
    assert metrics["profit_first_rate"] == 0.5


def test_summary_empty_and_all_winning_groups_are_safe() -> None:
    empty = summarize_event_group(pd.DataFrame(columns=["return_pct"]))
    winners = summarize_event_group(
        pd.DataFrame({"return_pct": [1.0, 2.0], "mfe_pct": [2.0, 3.0], "mae_pct": [-1.0, -1.0]})
    )

    assert empty["observation_count"] == 0
    assert empty["average_return_pct"] is None
    assert winners["profit_factor"] is None


def test_forward_gate_requires_the_full_independent_oos_threshold() -> None:
    passing = {
        "sample_period": "out_of_sample",
        "event_view": "independent",
        "observation_count": 100,
        "average_return_pct": 0.01,
        "profit_factor": 1.10,
        "win_rate": 0.45,
    }

    assert passes_forward_gate(passing)
    assert not passes_forward_gate({**passing, "event_view": "raw"})
    assert not passes_forward_gate({**passing, "sample_period": "full"})
    assert not passes_forward_gate({**passing, "observation_count": 99})
    assert not passes_forward_gate({**passing, "average_return_pct": 0.0})
    assert not passes_forward_gate({**passing, "profit_factor": 1.09})
    assert not passes_forward_gate({**passing, "win_rate": 0.449})
