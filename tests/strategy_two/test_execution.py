import importlib

import pandas as pd
import pytest

from core.quant.contracts import OrderSide
from core.quant.engine.backtest import BacktestEngine
from core.quant.engine.corporate_actions import CorporateActionBook
from core.quant.engine.costs import CostModel
from tests.quant.factors.conftest import make_bars


def provider(features, **kwargs):
    try:
        module = importlib.import_module("core.strategy_two.execution")
    except ModuleNotFoundError:
        pytest.fail("independent brick signal provider is not implemented")
    return module.BrickSignalProvider(features, **kwargs)


def sample(n=8):
    bars = make_bars([10.0] * n)
    bars["entry_basic"] = False
    bars.loc[0, "entry_basic"] = True
    bars["is_red"] = True
    return bars


def run(bars, policy, **kwargs):
    return importlib.import_module("core.strategy_two.execution").run_policy(
        bars, policy, initial_capital=1_000_000, **kwargs
    )


def test_buy_day_green_can_schedule_next_legal_open_exit():
    bars = sample()
    bars.loc[1, "is_red"] = False
    result = run(bars, provider(bars, exit_mode="first_non_red"))
    assert [fill.side for fill in result.fills] == [OrderSide.BUY, OrderSide.SELL]
    assert result.fills[0].trade_date == bars.trade_date.iloc[1]
    assert result.fills[1].trade_date == bars.trade_date.iloc[2]
    sell_order = next(order for order in result.orders if order.side == OrderSide.SELL)
    assert sell_order.signal_date == bars.trade_date.iloc[1]
    assert sell_order.price_field == "open"


def test_fixed_two_days_counts_buy_day_as_day_one():
    bars = sample()
    result = run(bars, provider(bars, horizon=2))
    assert result.fills[1].trade_date == bars.trade_date.iloc[3]


def test_no_same_stock_adds_on_repeated_entry_signals():
    bars = sample(6)
    bars["entry_basic"] = True
    result = run(bars, provider(bars, horizon=20))
    assert len(result.fills) == 1


def test_exit_order_persists_through_down_limit_and_stock_recovering_red():
    bars = sample()
    bars.loc[1, "is_red"] = False
    bars.loc[2, "down_limit"] = bars.loc[2, "open"]
    bars.loc[3, "is_suspended"] = True
    result = run(bars, provider(bars, exit_mode="first_non_red"))
    assert result.fills[-1].trade_date == bars.trade_date.iloc[4]
    assert len([order for order in result.orders if order.side == OrderSide.SELL]) == 1


def test_held_stock_can_exit_after_it_becomes_entry_ineligible():
    bars = sample()
    bars.loc[1:, "is_entry_eligible"] = False
    # Buy day eligibility must remain valid for its opening fill.
    bars.loc[1, "is_entry_eligible"] = True
    result = run(bars, provider(bars, horizon=2))
    assert result.fills[-1].side == OrderSide.SELL
    assert result.fills[-1].trade_date == bars.trade_date.iloc[3]


def test_invalid_horizon_and_duplicate_input_rejected():
    bars = sample()
    with pytest.raises(ValueError, match="horizon"):
        provider(bars, horizon=0)
    with pytest.raises(ValueError, match="duplicate"):
        provider(pd.concat([bars, bars.iloc[[0]]], ignore_index=True))


def test_partial_exit_does_not_duplicate_pending_sell_orders():
    bars = sample(14)
    bars.loc[3:, "volume_shares"] = 1000
    result = run(bars, provider(bars, horizon=2, entry_notional=10_000))
    sells = [order for order in result.orders if order.side == OrderSide.SELL]
    assert len(sells) == 1
    assert len([fill for fill in result.fills if fill.side == OrderSide.SELL]) == 10
    assert not any(position.total_shares for position in result.final_portfolio.positions.values())


def test_bonus_shares_listed_during_partial_exit_are_also_sold():
    bars = sample(15)
    bars.loc[3:, "volume_shares"] = 2000
    actions = CorporateActionBook(pd.DataFrame([dict(
        ts_code="600000.SH", record_date=bars.trade_date.iloc[1], ex_date=bars.trade_date.iloc[2],
        pay_date=bars.trade_date.iloc[2], div_listdate=bars.trade_date.iloc[4],
        cash_div=0, stk_div=0.1,
    )]))
    result = run(bars, provider(bars, horizon=2, entry_notional=10_000), corporate_actions=actions)
    assert sum(fill.quantity for fill in result.fills if fill.side == OrderSide.SELL) == 1100
    assert not any(position.total_shares for position in result.final_portfolio.positions.values())


def test_non_red_exit_intent_stays_active_for_later_bonus_shares():
    bars = sample(15)
    bars.loc[1, "is_red"] = False
    actions = CorporateActionBook(pd.DataFrame([dict(
        ts_code="600000.SH", record_date=bars.trade_date.iloc[1], ex_date=bars.trade_date.iloc[2],
        pay_date=bars.trade_date.iloc[2], div_listdate=bars.trade_date.iloc[4],
        cash_div=0, stk_div=0.1,
    )]))
    result = run(bars, provider(bars, exit_mode="first_non_red", entry_notional=10_000), corporate_actions=actions)
    assert sum(fill.quantity for fill in result.fills if fill.side == OrderSide.SELL) == 1100


def test_run_policy_charges_historical_not_latest_stamp_rate():
    bars = sample(8)
    bars["trade_date"] = pd.bdate_range("2020-01-02", periods=8).date
    result = run(bars, provider(bars, horizon=2, entry_notional=10_000))
    sell = result.fills[-1]
    assert sell.stamp_duty == round(sell.quantity * sell.price * 0.001, 2)
