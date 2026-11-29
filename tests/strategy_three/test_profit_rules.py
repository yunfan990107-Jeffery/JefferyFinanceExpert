import importlib

import pytest

from tests.strategy_three.test_exit_rules import row


def rules():
    try:
        return importlib.import_module('core.strategy_three.profit_rules')
    except ModuleNotFoundError:
        pytest.fail('isolated profit rules not implemented')


def test_only_six_registered_profit_hypotheses():
    module = rules()
    assert tuple(module.POLICIES) == ('pure_flight60', 'yellow_flight60', 's1_flight60',
                                     'pure_3221_60', 'yellow_3221_60', 's1_3221_60')
    assert all(spec['horizon'] == 60 for spec in module.POLICIES.values())


@pytest.mark.parametrize('name', ['pure_flight60', 'pure_3221_60'])
def test_pure_profit_does_not_smuggle_old_stop_bundle(name):
    rule = rules().ProfitRule(name, signal_low=11., cost_cont=10.)
    assert rule.on_close(row(continuous_close=9., yellow_line=12., white_line=12.,
                             is_st_approx=True, exit_s1=True, exit_didi=True), 5) is None
    assert rule.on_close(None, 59) is None
    assert rule.on_close(None, 60).reason == 'time_limit'


@pytest.mark.parametrize('method', ['flight60', '3221_60'])
def test_only_selected_protector_has_priority_over_profit(method):
    yellow = rules().ProfitRule('yellow_' + method, signal_low=9., cost_cont=10.)
    s1 = rules().ProfitRule('s1_' + method, signal_low=9., cost_cont=10.)
    both = row(continuous_close=16., yellow_line=17., exit_s1=True, exit_two_bulls=True)
    assert yellow.on_close(both, 3).reason == 'yellow_break'
    assert s1.on_close(both, 3).reason == 's1'
    assert yellow.on_close(row(exit_s1=True), 3) is None
    assert s1.on_close(row(yellow_line=12.), 3) is None


def test_flight_acknowledgement_arms_two_close_bbi_trail():
    rule = rules().ProfitRule('pure_flight60', signal_low=11., cost_cont=10.)
    assert rule.on_close(row(continuous_close=10.8), 2) is None
    action = rule.on_close(row(continuous_close=10.8, exit_two_bulls=True), 2)
    assert action.target_remaining == .5 and rule.stage == 0
    assert rule.on_close(row(continuous_close=9., exit_bbi=10.), 3) is None
    rule.on_fill(500, 1000, action, complete=True)
    assert rule.on_close(row(continuous_close=9., exit_bbi=10.), 4) is None
    assert rule.on_close(row(continuous_close=9., exit_bbi=10.), 5).reason == 'bbi_trail'


def test_3221_preserves_targets_and_actual_partial_acknowledgements():
    rule = rules().ProfitRule('pure_3221_60', signal_low=9., cost_cont=10.)
    action = rule.on_close(row(continuous_close=15.3), 1)
    assert action.stage == 3 and action.target_remaining == .3 and rule.stage == 0
    rule.on_fill(200, 1000, action, complete=False)
    assert rule.stage == 0 and rule.remaining_fraction == .8
    rule.on_fill(500, 800, action, complete=True)
    assert rule.stage == 3 and rule.remaining_fraction == pytest.approx(.3)
    assert rule.on_close(row(continuous_close=9.), 10) is None


@pytest.mark.parametrize('policy', ['fixed10', 'fixed20', 'fixed60', 'signal_low60', 'yellow60', 's1_60',
                                  'risk_no_time60', 'risk60', 'bbi_half60', 'flight60', '3221_60'])
@pytest.mark.parametrize('case', ['normal', 'blocked', 'partial', 'cash', 'stock', 'stock_partial'])
def test_injectable_kernel_is_identical_to_frozen_v1(policy, case):
    from tests.strategy_two.test_execution import sample
    from tests.strategy_three.test_exit_replay import engine
    import pandas as pd

    try:
        kernel = importlib.import_module('core.strategy_three.replay_kernel_v2').ReplayKernel
    except ModuleNotFoundError:
        pytest.fail('versioned injectable replay not implemented')
    bars = sample(80)
    actions = pd.DataFrame()
    if case == 'blocked':
        bars.loc[2:4, 'down_limit'] = bars.loc[2:4, 'open']
    if case in ('partial', 'stock_partial'):
        bars.loc[2:, 'volume_shares'] = 2000
    if case in ('cash', 'stock', 'stock_partial'):
        actions = pd.DataFrame([dict(ts_code='600000.SH', record_date=bars.trade_date.iloc[2],
            ex_date=bars.trade_date.iloc[3], pay_date=bars.trade_date.iloc[15],
            div_listdate=bars.trade_date.iloc[13], cash_div=.2 if case == 'cash' else 0,
            stk_div=.1 if case.startswith('stock') else 0)])
    old = engine(bars, actions=actions)
    new = kernel(old.frame, old.calendar, actions, entry_notional=10_000)
    a = old.event_policy(bars.trade_date.iloc[0], policy, include_trace=True)
    b = new.event_policy(bars.trade_date.iloc[0], policy, include_trace=True)
    # Pandas equality includes all nested fill, entitlement, dates, reasons and NaNs.
    pd.testing.assert_frame_equal(pd.DataFrame([a]), pd.DataFrame([b]))


def test_profit_replay_real_partial_fill_and_future_prefix_invariance():
    from tests.strategy_two.test_execution import sample
    from core.strategy_three.exit_rules import prepare_features
    import pandas as pd

    module = rules()
    bars = sample(80)
    bars['white_line'], bars['yellow_line'] = 11., 12.
    bars.loc[2:, ['open', 'close', 'continuous_open', 'continuous_close']] = 15.4
    bars['up_limit'] = 20.
    bars = prepare_features(bars, bars.iloc[:0])
    replay = module.ProfitReplay(bars, list(bars.trade_date), entry_notional=10_000)
    event = replay.event_policy(bars.trade_date.iloc[0], 'pure_3221_60')
    assert event['status'] == 'closed' and event['stage_completed'] == 3
    assert event['n_fills'] == 3 and event['ledger'][1]['quantity'] == 700
    short = module.ProfitReplay(bars.iloc[:8], list(bars.trade_date.iloc[:8]), entry_notional=10_000)
    prefix = short.event_policy(bars.trade_date.iloc[0], 'pure_3221_60')
    assert list(prefix['ledger']) == event['ledger'][:2]
    assert prefix['status'] == 'open'
