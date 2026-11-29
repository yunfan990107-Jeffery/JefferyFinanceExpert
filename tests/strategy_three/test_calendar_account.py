import importlib
from datetime import date, timedelta

import pandas as pd
import pytest


def module():
    try:
        return importlib.import_module('core.strategy_three.calendar_account')
    except ModuleNotFoundError:
        pytest.fail('calendar account adapter not implemented')


def sample(n=75, codes=('600000.SH',)):
    days = list(pd.bdate_range('2020-01-06', periods=n).date)
    rows = [dict(ts_code=c, trade_date=d, open=10., high=11., low=9., close=10.,
                 up_limit=20., down_limit=1., volume_shares=1_000_000.,
                 is_suspended=False, is_entry_eligible=True, is_tradable=True,
                 adj_factor=1., continuous_close=10., continuous_low=9., exit_bbi=9.,
                 exit_two_bulls=False, cash_hit=True, strict_four=True, legacy_v2=True)
            for d in days for c in codes]
    return days, pd.DataFrame(rows)


def run(frame, days, mode='strict_four', **kwargs):
    account = module().CalendarAccount(days, mode, **kwargs)
    for day, group in frame.groupby('trade_date', sort=True):
        account.step(day, group.set_index('ts_code', drop=False))
    return account


def test_holiday_week_uses_first_actual_market_session():
    dates = [date(2020, 1, 3), date(2020, 1, 7), date(2020, 1, 8), date(2020, 1, 13)]
    assert module().weekly_dates(dates) == {dates[0], dates[1], dates[3]}


def test_buys_next_open_no_adds_and_limits_cash_and_positions():
    days, frame = sample(codes=tuple(f'6000{i:02}.SH' for i in range(15)))
    acc = run(frame.iloc[:15 * 8], days[:8])
    buys = [f for f in acc.fills if f['side'] == 'buy']
    assert len(buys) == 10 and all(f['trade_date'] == days[1] for f in buys)
    assert min(r['cash'] for r in acc.nav) >= 0
    assert max(r['positions'] for r in acc.nav) == 10
    assert all(o['signal_date'] < o['target_date'] for o in acc.orders)


def test_weekly_uses_cash_pool_without_future_b1_membership():
    days, frame = sample(9)
    frame[['strict_four', 'legacy_v2']] = False
    assert len(run(frame, days, 'weekly').fills) == 1
    assert not run(frame, days, 'strict_four').fills


def test_rejected_buy_expires_and_uses_close_quantity_not_open():
    days, frame = sample(5)
    frame.loc[1, ['open', 'up_limit']] = 20.
    frame.loc[1:, ['strict_four', 'legacy_v2']] = False
    acc = run(frame, days)
    assert not acc.fills and len(acc.decisions) == 1
    assert acc.orders[0]['quantity'] == 10_000


def test_partial_half_only_arms_after_actual_completion():
    days, frame = sample(9)
    frame.loc[2:, ['continuous_close', 'close', 'open']] = 11.
    frame.loc[2, 'exit_two_bulls'] = True
    frame.loc[3:4, 'volume_shares'] = 20_000.
    frame.loc[3:, 'strict_four'] = False
    acc = run(frame.iloc[:5], days)
    assert acc.cycles['600000.SH'].rule.stage == 0
    assert sum(f['quantity'] for f in acc.fills if f['side'] == 'sell') == 4000
    acc.step(days[5], frame.iloc[[5]].set_index('ts_code', drop=False))
    assert acc.cycles['600000.SH'].rule.stage == 1
    assert sum(f['quantity'] for f in acc.fills if f['side'] == 'sell') == 5000


def test_timeout_replaces_unfilled_half_and_sells_next_open():
    days, frame = sample(64)
    frame.loc[2:, ['continuous_close', 'close', 'open']] = 11.
    frame.loc[2, 'exit_two_bulls'] = True
    frame.loc[3:60, 'down_limit'] = 11.
    frame.loc[1:, 'strict_four'] = False
    acc = run(frame, days)
    sell = [f for f in acc.fills if f['side'] == 'sell']
    assert len(sell) == 1 and sell[0]['quantity'] == 10_000
    assert sell[0]['reason'] == 'time_limit' and sell[0]['trade_date'] == days[61]


def test_unlisted_stock_rights_block_reentry_and_are_not_added_to_old_order():
    days, frame = sample(66)
    actions = pd.DataFrame([dict(ts_code='600000.SH', record_date=days[59],
        ex_date=days[60], pay_date=days[64], div_listdate=days[62], cash_div=.2, stk_div=.1)])
    acc = run(frame, days, actions=actions)
    sells = [f for f in acc.fills if f['side'] == 'sell']
    assert sells[0]['quantity'] == 10_000 and sells[0]['trade_date'] == days[61]
    assert sells[1]['quantity'] == 1000 and sells[1]['trade_date'] == days[63]
    assert len(acc.closed) == 1 and acc.closed[0]['cash_dividends'] == 2000
    assert [f['trade_date'] for f in acc.fills if f['side'] == 'buy'] == [days[1], days[64]]


def test_prefix_and_stress_replay_and_causal_ranking():
    days, frame = sample(8, codes=('600000.SH', '600001.SH'))
    acc = run(frame, days)
    prefix = run(frame[frame.trade_date <= days[5]], days[:6])
    assert acc.nav[:6] == prefix.nav
    assert [f for f in acc.fills if f['trade_date'] <= days[5]] == prefix.fills
    stress = run(frame, days, slippage=.002)
    assert stress.fills[0]['price'] > acc.fills[0]['price']
    assert stress.nav[-1]['equity'] < acc.nav[-1]['equity']
    assert module().rank_codes(days[0], ['b', 'a']) == module().rank_codes(days[0], ['a', 'b'])


def test_lag_weight_uses_only_prior_complete_year():
    nav = [dict(trade_date=date(2019, 12, 31), exposure=.2),
           dict(trade_date=date(2020, 1, 2), exposure=.9)]
    weekly = [dict(trade_date=date(2019, 12, 31), exposure=.8)]
    assert module().lag_weight(2020, nav, weekly) == pytest.approx(.025)
    assert module().lag_weight(2016, [], []) == .1


@pytest.mark.parametrize('case', ['normal', 'partial', 'cash', 'stock', 'blocked'])
def test_first_cycle_matches_frozen_event_kernel(case):
    from core.strategy_three.profit_rules import ProfitReplay
    days, frame = sample(70)
    frame['pre_close'] = 10.
    frame.loc[1:, 'strict_four'] = False
    frame.loc[2:, ['continuous_close', 'close', 'open']] = 11.
    frame.loc[2, 'exit_two_bulls'] = True
    if case == 'partial':
        frame.loc[3:5, 'volume_shares'] = 20_000.
    if case == 'blocked':
        frame.loc[3:5, 'down_limit'] = 11.
    actions = pd.DataFrame()
    if case in ('cash', 'stock'):
        actions = pd.DataFrame([dict(ts_code='600000.SH', record_date=days[2],
            ex_date=days[3], pay_date=days[15], div_listdate=days[13],
            cash_div=.2 if case == 'cash' else 0., stk_div=.1 if case == 'stock' else 0.)])
    acc = run(frame, days, actions=actions)
    old = ProfitReplay(frame, days, actions).event_policy(days[0], 'pure_flight60')
    assert acc.closed[0]['net_return'] == pytest.approx(old['return_10'])
    assert acc.closed[0]['exit_date'] == old['exit_date']
    assert [(f['trade_date'], f['quantity'], f['price']) for f in acc.fills] == [
        (f['trade_date'], f['quantity'], f['price']) for f in old['ledger']]


def test_account_report_math_and_bootstrap_resolution():
    try:
        study = importlib.import_module('core.strategy_three.calendar_study')
    except ModuleNotFoundError:
        pytest.fail('calendar account study not implemented')
    assert study.bootstrap([.001] * 130)['low'] == pytest.approx(.001)
    assert study.bootstrap([0.] * 130)['p_value'] == 1.
    assert study.bootstrap([.001] * 130)['p_value'] * 8 < .05


def test_independent_audit_detects_cash_tampering(tmp_path):
    try:
        audit = importlib.import_module('core.strategy_three.calendar_audit')
    except ModuleNotFoundError:
        pytest.fail('independent account ledger verifier not implemented')
    from core.strategy_three.calendar_study import export_account
    days, frame = sample(66)
    account = run(frame, days)
    folder = tmp_path / 'account'
    export_account(account, folder)
    result = audit.audit_account(folder, days)
    assert result['days'] == len(days) and result['cash_max_error'] < 1e-6
    nav = pd.read_parquet(folder / 'nav.parquet')
    nav.loc[10, 'cash'] += 1
    nav.to_parquet(folder / 'nav.parquet', index=False)
    with pytest.raises(AssertionError, match='cash ledger'):
        audit.audit_account(folder, days)
