import importlib

import pandas as pd
import pytest

from tests.strategy_three.test_calendar_account import sample


def account(calendar, entry='strict12', policy='fixed20', **kwargs):
    try:
        cls = importlib.import_module('core.strategy_three.strict12_account').Strict12Account
    except ModuleNotFoundError:
        pytest.fail('fixed twelve-condition portfolio adapter not implemented')
    return cls(calendar, entry, policy, **kwargs)


def inputs(n=70, codes=('600000.SH',)):
    days, frame = sample(n, codes)
    frame['pre_close'] = 10.
    frame['c12_risk'] = True
    frame['strict12_proxy'] = frame.trade_date.eq(days[0])
    return days, frame


def run(frame, days, entry='strict12', policy='fixed20', **kwargs):
    a = account(days, entry, policy, **kwargs)
    for day, part in frame.groupby('trade_date', sort=True):
        a.step(day, part.set_index('ts_code', drop=False))
    return a


def test_entry_alias_does_not_smuggle_cash_or_old_b1_filters():
    days, frame = inputs(8)
    frame[['cash_hit', 'strict_four']] = False
    original = frame.copy(deep=True)
    a = run(frame, days)
    assert len(a.fills) == 1 and a.fills[0]['side'] == 'buy'
    assert a.orders[0]['reason'] == 'strict12_proxy'
    pd.testing.assert_frame_equal(frame, original)
    frame.strict12_proxy = False
    frame.strict_four = True
    assert not run(frame, days).fills


def test_weekly_risk_is_full_pool_not_future_twelve_stock_list():
    days, frame = inputs(8)
    frame.strict12_proxy = False
    assert len(run(frame, days, 'weekly_risk').fills) == 1
    frame.c12_risk = False
    assert not run(frame, days, 'weekly_risk').fills


def test_fixed_twenty_counts_entry_day_and_sells_next_legal_open():
    days, frame = inputs()
    a = run(frame, days)
    assert [f['trade_date'] for f in a.fills] == [days[1], days[21]]
    assert a.closed[0]['exit_reason'] == 'time_limit'


@pytest.mark.parametrize('policy', ['fixed20', 'pure_flight60'])
@pytest.mark.parametrize('kind', ['ordinary', 'partial', 'stock_rights'])
def test_actual_first_cycle_matches_frozen_single_event(policy, kind):
    from core.strategy_three.replay_kernel_v2 import ReplayKernel
    from core.strategy_three.profit_rules import ProfitReplay
    days, frame = inputs()
    frame.loc[2:, ['open', 'close', 'continuous_close']] = 11.
    frame.loc[2, 'exit_two_bulls'] = True
    actions = pd.DataFrame()
    if kind == 'partial':
        frame.loc[3:24, 'volume_shares'] = 20_000.
    if kind == 'stock_rights':
        actions = pd.DataFrame([dict(ts_code='600000.SH', record_date=days[2],
            ex_date=days[3], pay_date=days[15], div_listdate=days[26],
            cash_div=.2, stk_div=.1)])
    a = run(frame, days, policy=policy, actions=actions)
    cls = ReplayKernel if policy == 'fixed20' else ProfitReplay
    event = cls(frame, days, actions).event_policy(days[0], policy)
    assert a.closed[0]['net_return'] == pytest.approx(event['return_10'])
    assert a.closed[0]['exit_date'] == event['exit_date']
    assert [(f['trade_date'], f['quantity'], f['price']) for f in a.fills] == [
        (f['trade_date'], f['quantity'], f['price']) for f in event['ledger']]


def test_prefix_stress_and_budget_constraints():
    days, frame = inputs(10, tuple(f'6000{i:02}.SH' for i in range(15)))
    a = run(frame, days)
    prefix = run(frame.loc[frame.trade_date <= days[5]], days[:6])
    assert a.nav[:6] == prefix.nav
    assert max(r['positions'] for r in a.nav) == 10 and min(r['cash'] for r in a.nav) >= 0
    stress = run(frame, days, slippage=.002)
    assert stress.fills[0]['price'] > a.fills[0]['price']
    assert stress.nav[-1]['equity'] < a.nav[-1]['equity']


def test_inconsistent_frozen_flags_and_unknown_reference_are_rejected():
    days, frame = inputs(8)
    frame.c12_risk = False
    with pytest.raises(ValueError, match='risk'):
        run(frame, days)
    with pytest.raises(ValueError):
        account(days, policy='optimized')


def test_registered_account_matrix_has_no_parameter_search():
    try:
        study = importlib.import_module('core.strategy_three.strict12_account_study')
    except ModuleNotFoundError:
        pytest.fail('registered strict12 capital study not implemented')
    specs = study.account_specs()
    assert len(specs) == len({s['name'] for s in specs}) == 8
    assert {(s['entry'], s['policy'], s['bp']) for s in specs} == {
        (entry, policy, bp) for entry in ('strict12', 'weekly_risk')
        for policy in ('fixed20', 'pure_flight60') for bp in (10, 20)}
