import importlib

import pandas as pd
import pytest

from core.strategy_three.strict12_account import Strict12Account
from core.strategy_three.profit_rules import ProfitReplay
from tests.strategy_three.test_strict12_account import inputs


def test_unexecutable_half_cannot_survive_until_later_stock_distribution():
    days, frame = inputs(70)
    frame.loc[2:, ['open', 'close', 'continuous_close']] = 11.
    frame['exit_two_bulls'] = False
    frame.loc[2, 'exit_two_bulls'] = True
    frame.loc[8:, ['open', 'close']] = 5.5
    frame.loc[8:, 'adj_factor'] = 2.
    frame['up_limit'], frame['down_limit'] = 1000., .01
    actions = pd.DataFrame([dict(ts_code='600000.SH', record_date=days[7],
        ex_date=days[8], pay_date=days[8], div_listdate=days[8], cash_div=0., stk_div=1.)])
    old = Strict12Account(days, 'strict12', 'pure_flight60', initial_capital=10_000., actions=actions)
    try:
        cls = importlib.import_module('core.strategy_three.strict12_account_v2').Strict12AccountV2
    except ModuleNotFoundError:
        pytest.fail('unexecutable partial cancellation not implemented')
    new = cls(days, 'strict12', 'pure_flight60', initial_capital=10_000., actions=actions)
    for day, group in frame.groupby('trade_date'):
        bars = group.set_index('ts_code', drop=False)
        old.step(day, bars)
        new.step(day, bars)
    engine = ProfitReplay(frame, days, actions)
    engine.entry_notional = 1000.
    event = engine.event_policy(days[0], 'pure_flight60')
    assert old.fills != new.fills, 'fixture must expose the original stale-action behavior'
    assert len(new.fills) == len(event['ledger']) == 2
    assert [(f['trade_date'], f['quantity'], f['price']) for f in new.fills] == [
        (f['trade_date'], f['quantity'], f['price']) for f in event['ledger']]
    assert new.closed[0]['net_return'] == pytest.approx(event['return_10'])
