from datetime import timedelta
import importlib

import numpy as np
import pandas as pd
import pytest

from core.quant.contracts import OrderSide
from core.quant.engine.corporate_actions import CorporateActionBook
from core.quant.engine.costs import CostModel
from core.strategy_two.execution import BrickSignalProvider, run_policy
from tests.strategy_two.test_execution import sample


def replay(frame, calendar=None, actions=None, **kwargs):
    try:
        module = importlib.import_module("core.strategy_two.events")
    except ModuleNotFoundError:
        pytest.fail("stock event replay is not implemented")
    return module.StockReplay(frame, list(frame.trade_date) if calendar is None else calendar, actions, **kwargs)


@pytest.mark.parametrize("case", ["fixed", "green", "blocked", "partial", "cash", "stock"])
def test_event_replay_matches_reference_fills_and_economic_pnl(case):
    bars = sample(20)
    actions = pd.DataFrame()
    mode = "first_non_red" if case == "green" else "fixed"
    if case == "green":
        bars.loc[1, "is_red"] = False
    if case == "blocked":
        bars.loc[3, "down_limit"] = bars.loc[3, "open"]
        bars.loc[4, "is_suspended"] = True
    if case == "partial":
        bars.loc[3:, "volume_shares"] = 2000
    if case in {"cash", "stock"}:
        actions = pd.DataFrame([dict(
            ts_code="600000.SH", record_date=bars.trade_date.iloc[1], ex_date=bars.trade_date.iloc[2],
            pay_date=bars.trade_date.iloc[8], div_listdate=bars.trade_date.iloc[5],
            cash_div=0.2 if case == "cash" else 0, stk_div=0.1 if case == "stock" else 0,
        )])
    costs = CostModel(slippage_rate=0.001)
    policy = BrickSignalProvider(bars, horizon=2, exit_mode=mode, entry_notional=10_000)
    reference = run_policy(bars, policy, initial_capital=1_000_000, cost_model=costs,
                           corporate_actions=CorporateActionBook(actions))
    actual = replay(bars, actions=actions, entry_notional=10_000).event(bars.trade_date.iloc[0], horizon=2, exit_mode=mode)
    assert actual["status"] == "closed"
    assert actual["entry_date"] == reference.fills[0].trade_date
    assert actual["exit_date"] == reference.fills[-1].trade_date
    assert actual["n_fills"] == len(reference.fills)
    if case == "cash":
        assert actual["ca_approx"]  # Stored net dividends are not a lot-specific dividend-tax ledger.
    buy_debit = sum(f.quantity * f.price + f.commission + f.stamp_duty + f.transfer_fee for f in reference.fills if f.side == OrderSide.BUY)
    assert actual["buy_debit_10"] == pytest.approx(buy_debit)
    economic_profit = reference.final_portfolio.equity({"600000.SH":10.0}) - 1_000_000
    assert actual["return_10"] == pytest.approx(economic_profit / buy_debit, abs=1e-10)


def test_missing_next_calendar_quote_rejects_instead_of_buying_later():
    bars = sample()
    calendar = list(bars.trade_date)
    bars = bars.drop(index=1).reset_index(drop=True)
    result = replay(bars, calendar=calendar).event(calendar[0], horizon=2)
    assert result["status"] == "rejected"
    assert result["reject_reason"] == "data_quality"


def test_open_terminal_position_is_retained_with_mark_not_fabricated_exit():
    bars = sample(6)
    result = replay(bars).event(bars.trade_date.iloc[0], horizon=20)
    assert result["status"] == "open"
    assert np.isnan(result["return_10"])
    assert np.isfinite(result["mark_return_10"])
    assert np.isfinite(result["mark_return_20"])
    assert result["mark_return_20"] <= result["mark_return_10"]
    assert result["remaining_shares"] > 0


def test_same_stock_dedup_uses_real_exit_state_not_unlimited_adds():
    bars = sample(12)
    bars["entry_basic"] = True
    events, skipped = replay(bars, entry_notional=10_000).signals("entry_basic", horizon=2)
    assert skipped > 0
    closed = [e for e in events if e["status"] == "closed"]
    assert all(a["exit_date"] <= b["signal_date"] for a,b in zip(closed,closed[1:]))
    assert len(events) + skipped == len(bars)


def test_stress_scenario_matches_fully_replayed_twenty_bp_fills():
    bars = sample(8)
    actual = replay(bars, entry_notional=10_000).event(bars.trade_date.iloc[0], horizon=2)
    policy = BrickSignalProvider(bars, horizon=2, entry_notional=10_000)
    reference = run_policy(bars, policy, initial_capital=1_000_000, cost_model=CostModel(slippage_rate=0.002))
    debit = reference.fills[0].quantity * reference.fills[0].price + reference.fills[0].commission + reference.fills[0].transfer_fee
    assert actual["return_20"] == pytest.approx((reference.final_portfolio.cash-1_000_000)/debit, abs=1e-10)


def test_event_exposes_trace_with_actual_exit_decision_date():
    bars = sample(8)
    bars.loc[1, "is_red"] = False
    actual = replay(bars, entry_notional=10_000).event(bars.trade_date.iloc[0], exit_mode="first_non_red", include_trace=True)
    assert actual["exit_signal_date"] == bars.trade_date.iloc[1]
    assert len(actual["fills"]) == 2
    assert actual["fills"][-1]["trade_date"] == bars.trade_date.iloc[2]


@pytest.mark.parametrize("seed", [2,13,77])
def test_random_paths_match_reference_full_fill_sequence(seed):
    from tests.quant.factors.conftest import random_walk_bars
    bars = random_walk_bars(seed,260)
    bars["entry_basic"] = np.arange(len(bars)) % 10 == 0
    bars["is_red"] = True
    policy = BrickSignalProvider(bars,horizon=5,entry_notional=10_000)
    reference = run_policy(bars,policy,initial_capital=1_000_000)
    kernel = replay(bars,entry_notional=10_000)
    events,_ = kernel.signals("entry_basic",horizon=5)
    actual = [fill for event in events for fill in kernel.event(event["signal_date"],horizon=5,include_trace=True)["fills"]]
    fields = ("side","trade_date","quantity","price","commission","stamp_duty","transfer_fee")
    assert [tuple(row[k] for k in fields) for row in actual] == [tuple(getattr(fill,k) for k in fields) for fill in reference.fills]
