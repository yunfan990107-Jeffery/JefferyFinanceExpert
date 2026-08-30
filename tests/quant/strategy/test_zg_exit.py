from __future__ import annotations

from datetime import date

import pandas as pd

from core.quant.strategy.zg_exit import (
    ExitAction,
    ZGExitRules,
    bbi_line,
    is_didi_stop,
    is_s1,
)
from core.quant.engine.portfolio import Position
from tests.quant.factors.conftest import make_bars


def test_bbi_is_average_of_ma_3_6_12_24() -> None:
    close = pd.Series(range(1, 31), dtype=float)

    actual = bbi_line(close)
    expected = sum(close.rolling(n, min_periods=1).mean() for n in (3, 6, 12, 24)) / 4

    pd.testing.assert_series_equal(actual, expected)


def test_didi_requires_two_bearish_candles_and_second_close_below_first_low() -> None:
    frame = pd.DataFrame(
        {
            "continuous_open": [10.5, 10.1],
            "continuous_low": [10.0, 9.6],
            "continuous_close": [10.1, 9.8],
        }
    )

    assert is_didi_stop(frame, 1)
    frame.loc[1, "continuous_close"] = 10.05
    assert not is_didi_stop(frame, 1)


def test_s1_requires_large_down_day_heavy_volume_and_white_line_break() -> None:
    frame = make_bars([10.0] * 6, [100.0] * 5 + [200.0])
    frame.loc[5, "continuous_open"] = 10.1
    frame.loc[5, "continuous_close"] = 9.6
    frame.loc[5, "close"] = 9.6
    frame.loc[5, "pre_close"] = 10.0

    assert is_s1(frame, 5, pd.Series([9.8] * 6))
    assert not is_s1(frame, 5, pd.Series([9.5] * 6))


def test_s1_v2_does_not_require_white_line_break() -> None:
    frame = make_bars([10.0] * 5 + [9.6], [100.0] * 5 + [200.0])
    frame.loc[5, "continuous_open"] = 10.1
    frame.loc[5, "open"] = 10.1
    frame.loc[5, "pre_close"] = 10.0

    assert is_s1(
        frame,
        5,
        pd.Series([9.5] * 6),
        require_white_break=False,
    )


def test_s1_decline_uses_raw_close_against_raw_pre_close() -> None:
    frame = make_bars([10.0] * 6, [100.0] * 6)
    frame.loc[5, "open"] = 10.0
    frame.loc[5, "close"] = 9.7
    frame.loc[5, "pre_close"] = 10.0
    frame.loc[5, "continuous_open"] = 100.0
    frame.loc[5, "continuous_close"] = 97.0
    frame.loc[:4, "volume_shares"] = 100.0
    frame.loc[5, "volume_shares"] = 160.0

    assert is_s1(
        frame,
        5,
        pd.Series([1_000.0] * 6),
        require_white_break=False,
    )


def test_standard_v2_s1_always_reduces_half() -> None:
    closes = [10.0] * 25 + [11.0, 10.56]
    volumes = [100.0] * 26 + [200.0]
    bars = make_bars(closes, volumes)
    bars.loc[26, "continuous_open"] = 11.0
    bars.loc[26, "open"] = 11.0
    position = Position(
        shares=1000,
        cost_amount=10_000,
        last_buy_date=bars.iloc[24]["trade_date"],
    )
    rules = ZGExitRules("zg_standard_v2", bars[["ts_code", "trade_date"]], bars)

    action = rules.should_exit(
        "600000.SH", bars.iloc[26]["trade_date"], position, bars.iloc[26]
    )

    assert action == ExitAction("s1_take_half", 0.5)


def test_standard_v2_exits_on_fourth_day_when_runup_below_three_percent() -> None:
    bars = make_bars([10.0] * 30)
    position = Position(
        shares=1000,
        cost_amount=10_000,
        last_buy_date=bars.iloc[26]["trade_date"],
    )
    rules = ZGExitRules("zg_standard_v2", bars[["ts_code", "trade_date"]], bars)

    action = rules.should_exit(
        "600000.SH", bars.iloc[29]["trade_date"], position, bars.iloc[29]
    )

    assert action == ExitAction("failed_to_escape_cost", 1.0)


def test_standard_v2_flight_takes_half_then_two_bbi_breaks_exit_rest() -> None:
    closes = [10.0] * 26 + [10.3, 10.61, 10.10, 10.05]
    bars = make_bars(closes)
    for idx in (26, 27):
        bars.loc[idx, "continuous_open"] = bars.loc[idx, "continuous_close"] * 0.99
        bars.loc[idx, "open"] = bars.loc[idx, "continuous_open"]
    position = Position(
        shares=1000,
        cost_amount=10_000,
        last_buy_date=bars.iloc[25]["trade_date"],
    )
    rules = ZGExitRules("zg_standard_v2", bars[["ts_code", "trade_date"]], bars)

    first = rules.should_exit(
        "600000.SH", bars.iloc[27]["trade_date"], position, bars.iloc[27]
    )
    assert first == ExitAction("flight_take_half", 0.5)

    assert rules.should_exit(
        "600000.SH", bars.iloc[28]["trade_date"], position, bars.iloc[28]
    ) is None
    final = rules.should_exit(
        "600000.SH", bars.iloc[29]["trade_date"], position, bars.iloc[29]
    )
    assert final == ExitAction("bbi_break_confirmed", 1.0)


def test_brick_ultrashort_v2_exits_when_next_day_is_green() -> None:
    bars = make_bars([10.0] * 30)
    signal_frame = bars[["ts_code", "trade_date"]].copy()
    signal_frame["zg.brick.v1.is_red"] = True
    signal_frame.loc[29, "zg.brick.v1.is_red"] = False
    signal_frame["zg.brick.v1.red_to_green"] = False
    signal_frame.loc[29, "zg.brick.v1.red_to_green"] = True
    position = Position(
        shares=1000,
        cost_amount=10_000,
        last_buy_date=bars.iloc[28]["trade_date"],
    )
    rules = ZGExitRules("zg_brick_ultrashort_v2", signal_frame, bars)

    action = rules.should_exit(
        "600000.SH", bars.iloc[29]["trade_date"], position, bars.iloc[29]
    )

    assert action == ExitAction("brick_turns_green", 1.0)


def test_hard_stop_has_priority_over_partial_profit_taking() -> None:
    bars = make_bars([10.0] * 30)
    signal_frame = bars[["ts_code", "trade_date"]].copy()
    rules = ZGExitRules("zg_swing_v1", signal_frame, bars)
    position = Position(shares=1000, cost_amount=10_000, last_buy_date=bars.iloc[-2]["trade_date"])
    last = bars.index[-1]
    bars.loc[last, "low"] = 8.0
    bars.loc[last, "continuous_low"] = 8.0
    bars.loc[last, "close"] = 8.5
    bars.loc[last, "continuous_close"] = 8.5
    rules = ZGExitRules("zg_swing_v1", signal_frame, bars)

    action = rules.should_exit("600000.SH", bars.iloc[-1]["trade_date"], position, bars.iloc[-1])

    assert action == ExitAction("signal_candle_stop", 1.0)


def test_brick_value_decline_sells_one_third_then_reversal_sells_half_remainder() -> None:
    bars = make_bars([10.0] * 30)
    signal_frame = bars[["ts_code", "trade_date"]].copy()
    signal_frame["zg.brick.v1.brick_value"] = list(range(29)) + [27]
    signal_frame["zg.brick.v1.red_to_green"] = False
    position = Position(shares=900, cost_amount=9_000, last_buy_date=bars.iloc[-3]["trade_date"])
    rules = ZGExitRules("zg_brick_v1", signal_frame, bars, {"hard_stop_enabled": False})

    first = rules.should_exit("600000.SH", bars.iloc[-1]["trade_date"], position, bars.iloc[-1])
    signal_frame.loc[signal_frame.index[-1], "zg.brick.v1.red_to_green"] = True
    rules = ZGExitRules("zg_brick_v1", signal_frame, bars, {"hard_stop_enabled": False})
    second = rules.should_exit("600000.SH", bars.iloc[-1]["trade_date"], position, bars.iloc[-1])

    assert first == ExitAction("brick_value_decline", 1 / 3)
    assert second == ExitAction("brick_red_to_green", 1 / 2)


def test_exit_state_resets_when_a_new_position_is_opened() -> None:
    bars = make_bars([10.0] * 28 + [12.0, 11.0])
    signal_frame = bars[["ts_code", "trade_date"]].copy()
    rules = ZGExitRules(
        "zg_swing_v1",
        signal_frame,
        bars,
        {"hard_stop_enabled": False, "peak_drawdown_pct": 0.05},
    )
    first_entry = Position(shares=1000, cost_amount=10_000, last_buy_date=bars.iloc[-3]["trade_date"])
    rules.should_exit("600000.SH", bars.iloc[-2]["trade_date"], first_entry, bars.iloc[-2])
    new_entry = Position(shares=1000, cost_amount=11_000, last_buy_date=bars.iloc[-1]["trade_date"])

    action = rules.should_exit("600000.SH", bars.iloc[-1]["trade_date"], new_entry, bars.iloc[-1])

    assert action is None


def test_brick_position_exits_after_two_days_without_lifting() -> None:
    bars = make_bars([10.0] * 30)
    signal_frame = bars[["ts_code", "trade_date"]].copy()
    position = Position(shares=900, cost_amount=9_000, last_buy_date=bars.iloc[-2]["trade_date"])
    rules = ZGExitRules("zg_brick_v1", signal_frame, bars, {"hard_stop_enabled": False})

    action = rules.should_exit("600000.SH", bars.iloc[-1]["trade_date"], position, bars.iloc[-1])

    assert action == ExitAction("brick_no_lift", 1.0)
