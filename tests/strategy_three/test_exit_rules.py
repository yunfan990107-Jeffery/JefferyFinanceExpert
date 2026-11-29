import numpy as np
import pandas as pd
import pytest


def row(**changes):
    result = dict(continuous_close=10.5, yellow_line=9., white_line=10., is_st_approx=False,
        exit_bbi=10., exit_didi=False, exit_s1=False, exit_two_bulls=False)
    result.update(changes)
    return result


def test_eleven_fixed_exit_policies_and_no_unbounded_timeout():
    from core.strategy_three.exit_rules import POLICIES
    assert tuple(POLICIES) == ('fixed10','fixed20','fixed60','signal_low60','yellow60','s1_60',
        'risk_no_time60','risk60','bbi_half60','flight60','3221_60')
    assert all(1 <= p['horizon'] <= 60 for p in POLICIES.values())


@pytest.mark.parametrize('policy,changes,reason', [
    ('signal_low60', dict(continuous_close=8.9), 'signal_low'),
    ('yellow60', dict(continuous_close=8.9), 'yellow_break'),
    ('s1_60', dict(exit_s1=True), 's1'),
    ('risk60', dict(exit_didi=True), 'didi'),
])
def test_individual_failure_signals_produce_full_exit(policy,changes,reason):
    from core.strategy_three.exit_rules import ExitRule
    rule = ExitRule(policy, signal_low=9., cost_cont=10.)
    action = rule.on_close(row(**changes),1)
    assert action.reason == reason and action.target_remaining == 0


def test_timeout_is_an_isolated_risk_bundle_component():
    from core.strategy_three.exit_rules import ExitRule
    low = row(continuous_close=10.1, white_line=11.)
    a = ExitRule('risk60', signal_low=9., cost_cont=10.)
    b = ExitRule('risk_no_time60', signal_low=9., cost_cont=10.)
    assert a.on_close(low,4).reason == 'failed_to_escape'
    assert b.on_close(low,4) is None
    assert b.on_close(None,60).reason == 'time_limit'


def test_white_break_only_after_holding_has_stood_above_and_breakeven_after_profit():
    from core.strategy_three.exit_rules import ExitRule
    a = ExitRule('risk_no_time60', signal_low=9., cost_cont=10.)
    assert a.on_close(row(continuous_close=9.9,white_line=10.1),1) is None
    a.on_close(row(continuous_close=10.2),2)
    assert a.on_close(row(continuous_close=10.1,white_line=10.15),3).reason == 'white_break'
    b = ExitRule('risk_no_time60', signal_low=9., cost_cont=10.)
    b.on_close(row(continuous_close=10.2,white_line=12.),1)
    assert b.on_close(row(continuous_close=10.,white_line=12.),2).reason == 'profit_back_to_cost'


def test_flight_requires_two_bulls_but_bbi_half_does_not_and_fill_ack_arms_trail():
    from core.strategy_three.exit_rules import ExitRule
    flight = ExitRule('flight60', signal_low=9., cost_cont=10.)
    half = ExitRule('bbi_half60', signal_low=9., cost_cont=10.)
    assert flight.on_close(row(continuous_close=10.6),2) is None
    assert half.on_close(row(continuous_close=10.6),2).target_remaining == .5
    action = flight.on_close(row(continuous_close=10.6,exit_two_bulls=True),2)
    assert action.target_remaining == .5 and flight.stage == 0
    assert flight.on_close(row(continuous_close=10.7,exit_two_bulls=True),3).stage == 1
    flight.on_fill(500,1000,action,complete=True)
    assert flight.stage == 1 and flight.remaining_fraction == .5
    assert flight.on_close(row(continuous_close=10.5,exit_bbi=10.6),4) is None
    assert flight.on_close(row(continuous_close=10.4,exit_bbi=10.6),5).reason == 'bbi_trail'


def test_3221_targets_cumulative_fraction_and_rejected_order_does_not_advance():
    from core.strategy_three.exit_rules import ExitRule
    rule = ExitRule('3221_60', signal_low=9., cost_cont=10.)
    first = rule.on_close(row(continuous_close=12.1),1)
    assert first.target_remaining == pytest.approx(.7) and rule.stage == 0
    jumped = rule.on_close(row(continuous_close=15.3),2)
    assert jumped.target_remaining == pytest.approx(.3) and jumped.stage == 3
    rule.on_fill(200,1000,jumped,complete=False)
    assert rule.remaining_fraction == .8 and rule.stage == 0
    rule.on_fill(500,800,jumped,complete=True)
    assert rule.remaining_fraction == pytest.approx(.3) and rule.stage == 3


def test_features_are_prefix_invariant_and_full_history_slice_aligned():
    from core.strategy_three.exit_rules import prepare_features
    from tests.quant.factors.conftest import random_walk_bars
    bars = random_walk_bars(42,200)
    bars['white_line'],bars['yellow_line'] = 10.,9.
    whole = prepare_features(bars,bars.iloc[:0])
    tail = prepare_features(bars.iloc[170:].reset_index(drop=True),bars.iloc[:170])
    pd.testing.assert_frame_equal(tail,whole.iloc[170:].reset_index(drop=True))
    pd.testing.assert_frame_equal(whole.iloc[:180],prepare_features(bars.iloc[:180],bars.iloc[:0]))
    assert np.isfinite(whole.exit_bbi).all()
