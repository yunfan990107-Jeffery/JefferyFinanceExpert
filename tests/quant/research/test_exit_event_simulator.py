"""双上五卖出同样本研究：事件模拟契约与状态机测试。"""

from __future__ import annotations

from datetime import date

import pandas as pd
import pytest

from core.quant.contracts import OrderSide
from core.quant.engine.costs import CostModel, shares_for_target
from core.quant.engine.portfolio import Position
from core.quant.research.exit_event_simulator import (
    EXIT_VARIANTS,
    PRICE_PANELS,
    ExitEvent,
    execute_event_fill,
    prepare_exit_frames,
    simulate_event,
    simulate_event_variants,
)
from core.quant.strategy.zg_exit import ZGExitRules


def test_exit_contract_pins_six_variants_and_two_panels() -> None:
    assert EXIT_VARIANTS == (
        "fixed_h5",
        "fixed_h10",
        "fixed_h20",
        "zg_3221_no_timeout",
        "ma_confirmed_break",
        "zg_3221_no_timeout_plus_ma",
    )
    assert PRICE_PANELS == ("same_close", "next_open")

    event = ExitEvent(
        event_id="600000.SH:2024-01-02",
        ts_code="600000.SH",
        signal_date=date(2024, 1, 2),
        signal_position=5,
    )

    assert event.signal_position == 5


def _stock_bars(ts_code: str, base: float, periods: int = 25) -> pd.DataFrame:
    closes = [base + index for index in range(periods)]
    dates = pd.bdate_range("2024-01-02", periods=periods).date
    previous = [closes[0], *closes[:-1]]
    return pd.DataFrame(
        {
            "ts_code": ts_code,
            "trade_date": dates,
            "open": closes,
            "high": [value + 0.5 for value in closes],
            "low": [value - 0.5 for value in closes],
            "close": closes,
            "pre_close": previous,
            "volume_shares": [100_000.0] * periods,
            "continuous_open": closes,
            "continuous_high": [value + 0.5 for value in closes],
            "continuous_low": [value - 0.5 for value in closes],
            "continuous_close": closes,
            "is_st_approx": [False] * periods,
            "up_limit": [value * 1.1 for value in previous],
            "down_limit": [value * 0.9 for value in previous],
            "is_suspended": [False] * periods,
            "is_tradable": [True] * periods,
            "is_entry_eligible": [True] * periods,
        }
    )


def _bar(**overrides) -> pd.Series:
    values = {
        "trade_date": date(2024, 1, 2),
        "open": 10.0,
        "high": 10.2,
        "low": 9.8,
        "close": 10.0,
        "continuous_open": 10.0,
        "continuous_close": 10.0,
        "volume_shares": 100_000.0,
        "up_limit": 11.0,
        "down_limit": 9.0,
        "is_suspended": False,
        "is_entry_eligible": True,
    }
    values.update(overrides)
    return pd.Series(values)


def test_prepare_exit_frames_computes_lines_without_cross_stock_leakage() -> None:
    bars = pd.concat(
        [_stock_bars("600000.SH", 10.0), _stock_bars("000001.SZ", 100.0)],
        ignore_index=True,
    )

    frames = prepare_exit_frames(bars)

    assert set(frames) == {"600000.SH", "000001.SZ"}
    assert frames["600000.SH"].iloc[4]["__ma5"] == pytest.approx(12.0)
    assert pd.isna(frames["000001.SZ"].iloc[3]["__ma5"])
    assert frames["000001.SZ"].iloc[4]["__ma5"] == pytest.approx(102.0)
    assert {
        "__ma20",
        "__white",
        "__yellow",
        "__didi_stop",
        "__s1_bearish",
        "__s1_doji",
    } <= set(frames["600000.SH"])


def test_execute_event_fill_applies_slippage_fees_lot_and_capacity() -> None:
    model = CostModel.load_defaults()
    bar = _bar()
    quantity = shares_for_target(
        100_000.0, 1.0, float(bar["continuous_close"]), model.lot_size
    )

    decision = execute_event_fill(
        OrderSide.BUY,
        bar,
        quantity,
        model,
        price_field="continuous_close",
        reason="entry",
    )

    assert decision.reject_reason is None
    assert decision.leg is not None
    assert decision.leg.quantity == 10_000
    assert decision.leg.quantity % 100 == 0
    assert decision.leg.fill_price == pytest.approx(10.01)
    assert decision.leg.fees >= 5.0


@pytest.mark.parametrize(
    ("side", "overrides", "expected"),
    [
        (OrderSide.BUY, {"is_suspended": True}, "suspended"),
        (OrderSide.BUY, {"close": 11.0}, "limit_locked"),
        (OrderSide.SELL, {"close": 9.0}, "limit_locked"),
    ],
)
def test_execute_event_fill_rejects_untradable_bar(
    side: OrderSide, overrides: dict[str, object], expected: str
) -> None:
    decision = execute_event_fill(
        side,
        _bar(**overrides),
        1_000,
        CostModel.load_defaults(),
        price_field="continuous_close",
        reason="test",
    )

    assert decision.leg is None
    assert decision.reject_reason == expected


def _zero_costs() -> CostModel:
    return CostModel(
        commission_rate=0.0,
        min_commission=0.0,
        stamp_duty_rate=0.0,
        transfer_fee_rate=0.0,
        slippage_rate=0.0,
        max_volume_participation=1.0,
    )


def _event_for(frame: pd.DataFrame, index: int = 24) -> ExitEvent:
    return ExitEvent(
        event_id=f"600000.SH:{frame.at[index, 'trade_date']}",
        ts_code="600000.SH",
        signal_date=frame.at[index, "trade_date"],
        signal_position=index,
    )


def _prepared_path(periods: int = 50, signal_index: int = 24) -> pd.DataFrame:
    raw = _stock_bars("600000.SH", 10.0, periods)
    # Keep test fills away from artificial price-limit boundaries.
    raw["up_limit"] = raw["close"] * 2.0
    raw["down_limit"] = raw["close"] * 0.5
    return prepare_exit_frames(raw)["600000.SH"]


@pytest.mark.parametrize(
    ("variant", "offset"),
    [("fixed_h5", 5), ("fixed_h10", 10), ("fixed_h20", 20)],
)
def test_fixed_holding_exits_on_existing_forward_horizon(
    variant: str, offset: int
) -> None:
    frame = _prepared_path()
    event = _event_for(frame)

    outcome = simulate_event(frame, event, "same_close", variant, _zero_costs())

    assert outcome.reject_reason is None
    assert outcome.exit_date == frame.at[24 + offset, "trade_date"]
    assert outcome.exit_reason == variant


def test_fixed_horizon_counts_tradable_days_after_stock_becomes_entry_ineligible() -> None:
    signal_index = 8
    bars = _stock_bars("600000.SH", 10.0, periods=35)
    bars.loc[signal_index + 1 :, "is_entry_eligible"] = False
    frame = prepare_exit_frames(bars)["600000.SH"]

    outcome = simulate_event(
        frame,
        _event_for(frame, signal_index),
        "same_close",
        "fixed_h5",
        _zero_costs(),
    )

    assert outcome.exit_date == frame.at[signal_index + 5, "trade_date"]
    assert outcome.reject_reason is None


def test_next_open_rejects_entry_after_fixed_exit_horizon() -> None:
    bars = _stock_bars("600000.SH", 10.0, periods=35)
    signal_index = 8
    bars.loc[signal_index + 1 : signal_index + 5, "open"] = bars.loc[
        signal_index + 1 : signal_index + 5, "up_limit"
    ]
    bars.loc[signal_index + 1 : signal_index + 5, "continuous_open"] = bars.loc[
        signal_index + 1 : signal_index + 5, "open"
    ]
    frame = prepare_exit_frames(bars)["600000.SH"]

    outcome = simulate_event(
        frame,
        _event_for(frame, signal_index),
        "next_open",
        "fixed_h5",
        _zero_costs(),
    )

    assert outcome.reject_reason == "entry_after_exit_horizon"
    assert outcome.exit_date is None
    assert outcome.remaining_quantity == 0


def test_next_open_entry_keeps_fixed_horizon_target_close() -> None:
    frame = _prepared_path()
    event = _event_for(frame)

    outcome = simulate_event(frame, event, "next_open", "fixed_h5", _zero_costs())

    assert outcome.entry_date == frame.at[25, "trade_date"]
    assert outcome.exit_date == frame.at[29, "trade_date"]


def _ma_path(closes: list[float], *, ma5: float = 10.0, ma20: float = 10.0) -> pd.DataFrame:
    frame = _prepared_path(periods=len(closes), signal_index=20)
    for column in ("open", "high", "low", "close", "continuous_open", "continuous_high", "continuous_low", "continuous_close"):
        frame[column] = closes
    frame["high"] = frame["continuous_high"] = frame["close"] + 0.2
    frame["low"] = frame["continuous_low"] = frame["close"] - 0.2
    frame["pre_close"] = frame["close"].shift(1).fillna(frame["close"])
    frame["up_limit"] = frame["close"] * 2.0
    frame["down_limit"] = frame["close"] * 0.5
    frame["__ma5"] = ma5
    frame["__ma20"] = ma20
    return frame


def test_ma_break_requires_cross_then_two_closes_below_same_line() -> None:
    closes = [10.5] * 21 + [9.8, 9.7] + [10.5] * 20
    frame = _ma_path(closes, ma5=10.0, ma20=9.0)

    outcome = simulate_event(
        frame, _event_for(frame, 20), "same_close", "ma_confirmed_break", _zero_costs()
    )

    assert outcome.exit_reason == "ma5_break_confirmed"
    assert outcome.exit_date == frame.at[22, "trade_date"]


def test_ma_recovery_resets_counter() -> None:
    closes = [10.5] * 21 + [9.8, 10.2] + [10.5] * 20
    frame = _ma_path(closes, ma5=10.0, ma20=9.0)

    outcome = simulate_event(
        frame, _event_for(frame, 20), "same_close", "ma_confirmed_break", _zero_costs()
    )

    assert outcome.exit_reason == "study_horizon_20"


def test_entry_below_ma20_without_new_cross_does_not_arm() -> None:
    closes = [9.8] * 45
    frame = _ma_path(closes, ma5=9.0, ma20=10.0)

    outcome = simulate_event(
        frame, _event_for(frame, 20), "same_close", "ma_confirmed_break", _zero_costs()
    )

    assert outcome.exit_reason == "study_horizon_20"


def test_ma20_can_confirm_while_ma5_stays_unbroken() -> None:
    closes = [10.5] * 21 + [9.8, 9.7] + [10.5] * 20
    frame = _ma_path(closes, ma5=9.0, ma20=10.0)

    outcome = simulate_event(
        frame, _event_for(frame, 20), "same_close", "ma_confirmed_break", _zero_costs()
    )

    assert outcome.exit_reason == "ma20_break_confirmed"
    assert outcome.exit_date == frame.at[22, "trade_date"]


def test_next_open_dynamic_horizon_forces_exit_on_following_open() -> None:
    closes = [10.5] * 45
    frame = _ma_path(closes, ma5=9.0, ma20=9.0)

    outcome = simulate_event(
        frame, _event_for(frame, 20), "next_open", "ma_confirmed_break", _zero_costs()
    )

    assert outcome.exit_reason == "study_horizon_20"
    assert outcome.exit_date == frame.at[41, "trade_date"]


def test_next_open_panel_executes_ma_exit_after_confirmation() -> None:
    closes = [10.5] * 22 + [9.8, 9.7, 9.6] + [10.5] * 20
    frame = _ma_path(closes, ma5=10.0, ma20=9.0)

    outcome = simulate_event(
        frame, _event_for(frame, 20), "next_open", "ma_confirmed_break", _zero_costs()
    )

    assert outcome.entry_date == frame.at[21, "trade_date"]
    assert outcome.exit_reason == "ma5_break_confirmed"
    assert outcome.exit_date == frame.at[24, "trade_date"]


def _safe_3221_path(periods: int = 45) -> pd.DataFrame:
    frame = _ma_path([10.0] * periods, ma5=9.0, ma20=9.0)
    frame["__yellow"] = 9.0
    frame["__white"] = 9.0
    frame["__didi_stop"] = False
    frame["__s1_bearish"] = False
    frame["__s1_doji"] = False
    frame["is_st_approx"] = False
    frame.loc[20, "continuous_low"] = 9.5
    return frame


def test_3221_no_timeout_does_not_exit_on_day_four_without_three_percent_runup() -> None:
    frame = _safe_3221_path()

    outcome = simulate_event(
        frame, _event_for(frame, 20), "same_close", "zg_3221_no_timeout", _zero_costs()
    )

    assert outcome.exit_reason == "study_horizon_20"
    assert all(leg.reason != "failed_to_escape_cost" for leg in outcome.legs)


@pytest.mark.parametrize(
    "reason",
    [
        "signal_candle_stop",
        "yellow_line_break",
        "white_line_break",
        "profit_back_to_cost",
        "didi_stop",
        "s1_volume_bearish",
        "s1_high_volume_doji",
    ],
)
def test_3221_no_timeout_keeps_each_full_exit(reason: str) -> None:
    frame = _safe_3221_path()
    if reason == "signal_candle_stop":
        frame.loc[21, ["close", "continuous_close"]] = 9.4
        frame["__yellow"] = 0.0
        frame["__white"] = 0.0
    elif reason == "yellow_line_break":
        frame.loc[21, ["close", "continuous_close"]] = 9.8
        frame.loc[21, "__yellow"] = 10.0
    elif reason == "white_line_break":
        frame.loc[20, "__white"] = 9.5
        frame.loc[21, ["close", "continuous_close"]] = 9.8
        frame.loc[21, "__white"] = 10.0
        frame["__yellow"] = 0.0
        frame.loc[20, "continuous_low"] = 0.0
    elif reason == "profit_back_to_cost":
        frame.loc[21, ["close", "continuous_close"]] = 10.5
        frame.loc[22, ["close", "continuous_close"]] = 10.0
    elif reason == "didi_stop":
        frame.loc[21, "__didi_stop"] = True
    elif reason == "s1_volume_bearish":
        frame.loc[21, "__s1_bearish"] = True
    else:
        frame.loc[21, "__s1_doji"] = True

    outcome = simulate_event(
        frame, _event_for(frame, 20), "same_close", "zg_3221_no_timeout", _zero_costs()
    )

    assert outcome.exit_reason == reason
    assert outcome.remaining_quantity == 0


def test_3221_profit_stages_sell_30_20_20_percent_of_initial_position() -> None:
    frame = _safe_3221_path()
    closes = {21: 12.0, 22: 13.5, 23: 15.1875}
    closes.update({index: 16.0 for index in range(24, len(frame))})
    for index, close in closes.items():
        frame.loc[index, ["open", "close", "continuous_open", "continuous_close"]] = close
        frame.loc[index, "up_limit"] = close * 2.0
        frame.loc[index, "down_limit"] = close * 0.5

    outcome = simulate_event(
        frame, _event_for(frame, 20), "same_close", "zg_3221_no_timeout", _zero_costs()
    )

    assert [leg.quantity for leg in outcome.legs[:3]] == [3_000, 2_000, 2_000]
    assert [leg.cumulative_initial_fraction for leg in outcome.legs[:3]] == pytest.approx(
        [0.30, 0.50, 0.70]
    )
    assert outcome.legs[-1].reason == "study_horizon_20"
    assert outcome.legs[-1].cumulative_initial_fraction == pytest.approx(1.0)


def test_research_3221_matches_production_profit_stages_except_timeout() -> None:
    frame = _safe_3221_path()
    for index, close in {21: 12.0, 22: 13.5, 23: 15.1875}.items():
        frame.loc[index, ["open", "close", "continuous_open", "continuous_close"]] = close
        frame.loc[index, "high"] = close
        frame.loc[index, "low"] = close
        frame.loc[index, "continuous_low"] = close
        frame.loc[index, "up_limit"] = close * 2.0
        frame.loc[index, "down_limit"] = close * 0.5

    research = simulate_event(
        frame, _event_for(frame, 20), "same_close", "zg_3221_no_timeout", _zero_costs()
    )
    production = ZGExitRules(
        "zg_3221_v1",
        frame[["ts_code", "trade_date"]],
        frame,
        params={"escape_max_days": 10_000},
        economic_close_field="continuous_close",
        entry_fill_at="same_close",
    )
    position = Position(
        shares=10_000,
        cost_amount=100_000.0,
        last_buy_date=frame.at[20, "trade_date"],
    )
    production_actions: list[tuple[str, float]] = []
    cumulative_sold = 0.0
    for index in (21, 22, 23):
        action = production.should_exit(
            "600000.SH", frame.at[index, "trade_date"], position, frame.iloc[index]
        )
        assert action is not None
        sold_fraction = (1.0 - cumulative_sold) * action.fraction
        cumulative_sold += sold_fraction
        production_actions.append((action.reason, cumulative_sold))
        sold = round(position.shares * action.fraction)
        position.shares -= sold
        position.cost_amount = position.shares * 10.0

    research_actions = [
        (leg.reason, leg.cumulative_initial_fraction) for leg in research.legs[:3]
    ]
    assert research_actions == pytest.approx(production_actions)


def test_3221_full_exit_has_priority_over_profit_stage() -> None:
    frame = _safe_3221_path()
    frame.loc[21, ["open", "close", "continuous_open", "continuous_close"]] = 12.0
    frame.loc[21, "__s1_bearish"] = True

    outcome = simulate_event(
        frame, _event_for(frame, 20), "same_close", "zg_3221_no_timeout", _zero_costs()
    )

    assert len(outcome.legs) == 1
    assert outcome.exit_reason == "s1_volume_bearish"
    assert outcome.legs[0].cumulative_initial_fraction == pytest.approx(1.0)


def test_3221_plus_ma_uses_confirmed_ma_exit_before_partial_profit() -> None:
    frame = _safe_3221_path()
    frame["__ma5"] = 10.0
    frame.loc[20, ["close", "continuous_close"]] = 10.5
    frame.loc[20, "continuous_low"] = 0.0
    frame.loc[21, ["close", "continuous_close"]] = 9.8
    frame.loc[22, ["close", "continuous_close"]] = 9.7

    outcome = simulate_event(
        frame,
        _event_for(frame, 20),
        "same_close",
        "zg_3221_no_timeout_plus_ma",
        _zero_costs(),
    )

    assert outcome.exit_reason == "ma5_break_confirmed"
    assert outcome.exit_date == frame.at[22, "trade_date"]


@pytest.mark.parametrize("price_panel", PRICE_PANELS)
def test_shared_entry_matrix_matches_individual_simulations(price_panel: str) -> None:
    frame = _safe_3221_path()
    event = _event_for(frame, 20)
    costs = _zero_costs()

    shared = simulate_event_variants(frame, event, price_panel, costs)
    individual = [
        simulate_event(frame, event, price_panel, variant, costs)
        for variant in EXIT_VARIANTS
    ]

    assert [outcome.to_dict() for outcome in shared] == [
        outcome.to_dict() for outcome in individual
    ]
