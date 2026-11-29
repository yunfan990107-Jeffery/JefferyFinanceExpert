import importlib

import numpy as np
import pandas as pd
import pytest

from core.quant.engine.corporate_actions import CorporateActionBook
from core.strategy_two.events import StockReplay
from tests.strategy_two.test_execution import sample


def module():
    try:
        return importlib.import_module("core.strategy_two.overnight")
    except ModuleNotFoundError:
        pytest.fail("independent overnight study is not implemented")


def test_price_volume_uses_previous_five_quotes_and_never_requires_yellow():
    bars = sample(8)
    bars["entry_naked"] = True
    bars["close_above_yellow"] = False
    bars["volume_shares"] = 1000.0
    bars.loc[5,"volume_shares"] = 1500.0
    bars.loc[5,["open","close","pre_close","low","high"]] = [10,10.2,10,9.9,10.25]
    result = module().volume_price_features(bars)
    assert result.loc[5,"volume_ratio5"]==pytest.approx(1.5)
    assert result.loc[5,"pv_combined"]
    assert not result.loc[4,"pv_volume"]
    altered = bars.copy(); altered.loc[6:,"volume_shares"] = 1e12
    pd.testing.assert_frame_equal(result.iloc[:6],module().volume_price_features(altered).iloc[:6])


def test_price_volume_supports_prior_history_without_early_window_imputation():
    bars = sample(8); bars["entry_naked"] = True
    full = module().volume_price_features(bars)
    sliced = module().volume_price_features(bars.iloc[5:],volume_history=bars[["ts_code","trade_date","volume_shares"]])
    np.testing.assert_allclose(full.volume_ratio5.iloc[5:],sliced.volume_ratio5)


def test_close_open_fills_at_close_then_next_open_not_same_day():
    bars = sample(6); bars["open"] = 10.0
    bars.loc[0,["close","high"]] = [10.4,10.5]
    replay = module().OvernightReplay(bars,list(bars.trade_date))
    result = replay.label(bars.trade_date.iloc[0],timing="close_open",include_trace=True)
    assert result["theoretical"]
    assert result["entry_date"]==bars.trade_date.iloc[0]
    assert result["exit_date"]==bars.trade_date.iloc[1]
    assert result["fills"][0]["price"]==pytest.approx(10.4104)
    assert result["fills"][1]["price"]==pytest.approx(9.99)
    assert result["return_20"]<result["return_10"]


def test_open_open_exactly_matches_existing_h1_and_does_not_change_old_kernel():
    bars = sample(8)
    expected = StockReplay(bars,list(bars.trade_date)).event(bars.trade_date.iloc[0],horizon=1,include_trace=True)
    actual = module().OvernightReplay(bars,list(bars.trade_date)).label(bars.trade_date.iloc[0],timing="open_open",include_trace=True)
    assert not actual.pop("theoretical")
    actual.pop("timing")
    assert actual==expected


def test_close_order_checks_close_limit_and_sells_persist_through_missing_quote():
    bars = sample(6)
    bars.loc[0,"close"] = bars.loc[0,"up_limit"]
    assert module().OvernightReplay(bars,list(bars.trade_date)).label(bars.trade_date.iloc[0],timing="close_open")["status"]=="rejected"
    bars = sample(6); calendar = list(bars.trade_date)
    bars = bars.drop(index=1)
    result = module().OvernightReplay(bars,calendar).label(calendar[0],timing="close_open")
    assert result["exit_date"]==calendar[2]


def test_close_capture_bonus_rights_exit_intent_remains_after_listing():
    bars = sample(8)
    actions = pd.DataFrame([dict(ts_code="600000.SH",record_date=bars.trade_date.iloc[0],
                                ex_date=bars.trade_date.iloc[1],pay_date=bars.trade_date.iloc[4],
                                div_listdate=bars.trade_date.iloc[3],cash_div=0.2,stk_div=0.1)])
    result = module().OvernightReplay(bars,list(bars.trade_date),actions).label(bars.trade_date.iloc[0],timing="close_open",include_trace=True)
    assert result["status"]=="closed"
    assert result["exit_date"]==bars.trade_date.iloc[4]
    assert result["cash_dividends"]==pytest.approx(result["entry_quantity"]*0.2)
    assert result["ca_approx"]
    assert len(result["fills"])==3


def test_last_close_remains_open_and_same_stock_signals_are_deduplicated():
    bars = sample(8); bars["pv_base"] = True
    replay = module().OvernightReplay(bars,list(bars.trade_date))
    last = replay.label(bars.trade_date.iloc[-1],timing="close_open")
    assert last["status"]=="open" and last["entry_date"]==bars.trade_date.iloc[-1]
    bars.loc[1:3,"is_suspended"] = True
    replay = module().OvernightReplay(bars,list(bars.trade_date))
    events,skips = replay.selected(bars.loc[bars.pv_base,"trade_date"],timing="close_open")
    assert skips>0
    assert len(events)+skips==len(bars)


def test_twenty_bp_closing_label_matches_full_twenty_bp_fill_path():
    from dataclasses import replace
    from core.strategy_two.costs import HistoricalCostSchedule
    bars = sample(8)
    reference = module().OvernightReplay(bars,list(bars.trade_date))
    reference.schedule = HistoricalCostSchedule(replace(reference.schedule.base,slippage_rate=0.002))
    expected = reference.label(bars.trade_date.iloc[0],timing="close_open")
    actual = module().OvernightReplay(bars,list(bars.trade_date)).label(bars.trade_date.iloc[0],timing="close_open")
    assert actual["return_20"]==pytest.approx(expected["return_10"],abs=1e-12)


@pytest.mark.parametrize("case",["plain","cash","locked","partial"])
def test_close_ledger_matches_independent_full_engine(case):
    from core.quant.contracts import OrderRequest,OrderSide
    from core.quant.engine.backtest import BacktestEngine
    from core.quant.engine.costs import CostModel
    from tests.quant.factors.conftest import random_walk_bars
    bars = random_walk_bars(19,30)
    bars["is_red"] = True
    actions = pd.DataFrame()
    if case=="cash":
        actions = pd.DataFrame([dict(ts_code="600000.SH",record_date=bars.trade_date.iloc[0],
                                    ex_date=bars.trade_date.iloc[1],pay_date=bars.trade_date.iloc[5],cash_div=0.1,stk_div=0)])
    if case=="locked":
        bars.loc[1,"down_limit"] = bars.open.iloc[1]
    if case=="partial":
        bars.loc[1,"volume_shares"] = 1000
    quantity = int(100000/bars.close.iloc[0]/100)*100
    def provider(day,portfolio,market):
        if day!=bars.trade_date.iloc[0]:
            return []
        return [OrderRequest("buy","600000.SH",OrderSide.BUY,day,day,quantity,price_field="close"),
                OrderRequest("sell","600000.SH",OrderSide.SELL,day,day,quantity,persistent=True,price_field="open")]
    expected = BacktestEngine(bars,1_000_000,CostModel(slippage_rate=0.001),corporate_actions=CorporateActionBook(actions)).run(provider)
    actual = module().OvernightReplay(bars,list(bars.trade_date),actions).label(bars.trade_date.iloc[0],timing="close_open",include_trace=True)
    assert [(f["trade_date"],f["side"],f["quantity"],f["price"]) for f in actual["fills"]]==[(f.trade_date,f.side,f.quantity,f.price) for f in expected.fills]
    pnl = expected.final_portfolio.equity({"600000.SH":float(bars.close.iloc[-1])})-1_000_000
    assert actual["return_10"]==pytest.approx(pnl/actual["buy_debit_10"],abs=1e-10)
