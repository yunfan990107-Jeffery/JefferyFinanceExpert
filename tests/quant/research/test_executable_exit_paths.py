from datetime import date
import pandas as pd
import pytest
import numpy as np
from dataclasses import asdict
from core.quant.contracts import OrderSide
from core.quant.engine.costs import CostModel
from core.quant.research.executable_exit_paths import EntryEpisode, replay_path, mature_episode_ids


def test_database_timestamp_action_window():
    from core.quant.research.strategy_one_d40 import settlement_bound
    actions = pd.DataFrame([dict(record_date=pd.Timestamp('2021-01-05'),
        ex_date=pd.Timestamp('2021-01-20'), pay_date=pd.Timestamp('2021-01-25'),
        div_listdate=pd.NaT)])
    assert settlement_bound(actions,date(2021,1,4),date(2021,1,10),date(2021,2,1)) == date(2021,1,25)


def test_audit_uses_broker_python_float_rounding():
    from core.quant.research.strategy_one_d40 import expected_fill_price
    assert expected_fill_price(CostModel(slippage_rate=.001),OrderSide.BUY,np.float64(12.55)) == 12.5625


def fixture(closes=None):
    days = list(pd.bdate_range('2021-01-04', periods=10).date)
    closes = closes or [100.] * 10
    bars = pd.DataFrame([dict(ts_code='600000.SH', trade_date=d, open=c, high=c,
        low=c, close=c, continuous_close=c, volume_shares=100000, up_limit=200.,
        down_limit=1., is_suspended=False, is_st_approx=False,
        is_tradable=True, is_entry_eligible=True) for d,c in zip(days, closes)])
    entry = EntryEpisode('e1', '600000.SH', days[0], days[1], 1000)
    return days, bars, entry


def test_stock_observation_clock_next_open_and_costs():
    days, bars, entry = fixture()
    label, result = replay_path(entry, bars, days, pd.DataFrame(), CostModel(slippage_rate=.001), 3, False)
    assert label['status'] == 'complete'
    assert label['exit_date'] == days[4].isoformat()
    assert result.orders[-1].signal_date == days[3]
    assert result.fills[0].price == 100.1
    assert result.fills[-1].price == 99.9
    assert label['net_pnl'] < -200
    assert label['age_at_request'] == 3


def test_blocked_exit_retries_not_same_close():
    days, bars, entry = fixture()
    bars.loc[4, 'is_suspended'] = True
    label, result = replay_path(entry, bars, days, pd.DataFrame(), CostModel(), 3, False)
    assert label['exit_date'] == days[5].isoformat()
    assert len([f for f in result.fills if f.side == OrderSide.SELL]) == 1


def test_risk_stop_uses_actual_cost_then_next_open():
    days, bars, entry = fixture([100.,100.,92.,85.,85.,85.,85.,85.,85.,85.])
    label, result = replay_path(entry, bars, days, pd.DataFrame(), CostModel(), 20, True)
    assert label['exit_date'] == days[3].isoformat()
    assert label['return_pct'] < -15
    assert result.fills[-1].reason == 'stop_loss'


def test_censored_path_is_not_zero_return():
    days, bars, entry = fixture()
    label, _ = replay_path(entry, bars, days, pd.DataFrame(), CostModel(), 20, False)
    assert label['status'] == 'censored'
    assert pd.isna(label['return_pct'])


def test_partial_exit_sells_exact_position_without_reentry():
    days, bars, entry = fixture()
    bars.loc[4:, 'volume_shares'] = 2000
    label, result = replay_path(entry,bars,days,pd.DataFrame(),CostModel(),3,False)
    sells = [f for f in result.fills if f.side == OrderSide.SELL]
    assert label['status'] == 'complete'
    assert len(sells) == 5
    assert sum(f.quantity for f in sells) == entry.quantity
    assert len([f for f in result.fills if f.side == OrderSide.BUY]) == 1
    assert result.final_portfolio.positions[entry.ts_code].total_shares == 0


def test_record_date_without_symbol_bar_and_pending_stock_rights():
    days, bars, entry = fixture()
    bars = bars.drop(index=2)
    actions = pd.DataFrame([dict(ts_code=entry.ts_code,record_date=days[2],ex_date=days[3],
        pay_date=days[3],div_listdate=days[6],cash_div=1.,stk_div=.5)])
    label, result = replay_path(entry,bars,days,actions,CostModel(),2,False)
    assert label['status'] == 'complete'
    assert label['quantity_sold'] == 1500
    assert label['maturity_date'] == days[7].isoformat()
    assert sum(e.cash_amount for e in result.corporate_actions) == 1000.


def test_unsettled_cash_entitlement_is_censored_after_position_closed():
    days, bars, entry = fixture()
    actions = pd.DataFrame([dict(ts_code=entry.ts_code,record_date=days[2],ex_date=days[6],
        pay_date=days[7],div_listdate=days[6],cash_div=1.,stk_div=0.)])
    label, _ = replay_path(entry,bars.iloc[:5],days[:5],actions,CostModel(),2,False)
    assert label['status'] == 'censored'
    assert label['censor_reason'] == 'unsettled_action'
    assert pd.isna(label['economic_return_pct'])


def test_cash_entitlement_after_sale_has_separate_cashflow_label():
    days, bars, entry = fixture()
    actions = pd.DataFrame([dict(ts_code=entry.ts_code, record_date=days[2], ex_date=days[6],
        pay_date=days[7], div_listdate=days[6], cash_div=1., stk_div=0.)])
    label, result = replay_path(entry, bars, days, actions, CostModel(), 2, False)
    assert label['exit_date'] == days[3].isoformat()
    assert label['economic_net_pnl'] == pytest.approx(label['net_pnl'] + 1000.)
    assert label['maturity_date'] == days[7].isoformat()
    assert sum(a.cash_amount for a in result.corporate_actions) == 1000.


def test_maturity_is_whole_episode_strict_and_requires_all_paths():
    rows = pd.DataFrame([dict(episode_id='e1', scenario=s, status='complete', maturity_date=d)
        for s,d in [('a','2020-12-31'),('b','2021-01-01')]] +
        [dict(episode_id='e2', scenario='a', status='complete', maturity_date='2020-01-01')])
    assert mature_episode_ids(rows, date(2021,1,1), ['a','b']) == set()
    assert mature_episode_ids(rows, date(2021,1,2), ['a','b']) == {'e1'}


def test_saved_ledger_review_rejects_changed_cashflow_label():
    from core.quant.research.exit_path_review import validate_path_tables
    days,bars,entry = fixture()
    label,result = replay_path(entry,bars,days,pd.DataFrame(),CostModel(),3,False)
    paths = pd.DataFrame([label])
    def table(items):
        frame = pd.DataFrame([dict(episode_id=entry.episode_id,scenario=label['scenario'],**asdict(i)) for i in items])
        for col in ['trade_date','signal_date','target_date']:
            if col in frame:
                frame[col] = frame[col].map(str)
        return frame
    fills,orders = table(result.fills),table(result.orders)
    assert validate_path_tables(paths,fills,orders,pd.DataFrame(),[label['scenario']])['complete_cashflows_checked']==1
    paths.loc[0,'economic_net_pnl'] += 1
    with pytest.raises(ValueError,match='cashflow label drift'):
        validate_path_tables(paths,fills,orders,pd.DataFrame(),[label['scenario']])
