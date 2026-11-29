from dataclasses import replace

import pandas as pd

from core.strategy_two.events import StockReplay
from tests.strategy_two.test_execution import sample


def test_stop7_uses_first_close_not_best_future_exit_and_never_more_than_twenty():
    from core.strategy_three.stop7_study import stop_horizon
    bars=sample(40)
    bars.loc[3,'close']=9.2
    replay=StockReplay(bars,list(bars.trade_date),entry_notional=10_000)
    h,reason=stop_horizon(replay,bars.trade_date.iloc[0])
    assert h==3 and reason=='stop7'
    bars.loc[4:,'close']=1.
    again=StockReplay(bars,list(bars.trade_date),entry_notional=10_000)
    assert stop_horizon(again,bars.trade_date.iloc[0])==(h,reason)
    plain=sample(40)
    assert stop_horizon(StockReplay(plain,list(plain.trade_date),entry_notional=10_000),plain.trade_date.iloc[0])==(20,'time_limit')


def test_stock_dividend_adjusts_average_cost_before_testing_seven_percent():
    from core.strategy_three.stop7_study import stop_horizon
    bars=sample(40)
    bars.loc[3:,'close']=9.1
    actions=pd.DataFrame([dict(ts_code='600000.SH',record_date=bars.trade_date.iloc[2],ex_date=bars.trade_date.iloc[3],
        div_listdate=bars.trade_date.iloc[4],cash_div=0.,stk_div=.1)])
    replay=StockReplay(bars,list(bars.trade_date),actions,entry_notional=10_000)
    assert stop_horizon(replay,bars.trade_date.iloc[0])==(20,'time_limit')


def test_rejected_entry_remains_rejected_instead_of_buying_later():
    from core.strategy_three.stop7_study import stop_horizon
    bars=sample(30);calendar=list(bars.trade_date)
    replay=StockReplay(bars.drop(index=1),calendar,entry_notional=10_000)
    assert stop_horizon(replay,calendar[0])==(20,'rejected_entry')
