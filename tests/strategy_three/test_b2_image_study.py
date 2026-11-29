import importlib

import pandas as pd
import pytest

from tests.strategy_three.test_strict12_account import inputs


def module():
    try:
        return importlib.import_module('core.strategy_three.b2_image_study')
    except ModuleNotFoundError:
        pytest.fail('image B2 actual-cost event study not implemented')


@pytest.mark.parametrize('policy', ['fixed20', 'pure_flight60'])
def test_each_exit_uses_real_next_open_and_signal_close_size(policy):
    days, frame = inputs(75)
    frame.loc[2, ['close', 'continuous_close']] = 11.
    frame.loc[3, 'open'] = 12.
    engine = module().image_replay(frame, days, policy=policy, bp=20)
    event = engine.event_policy(days[2], policy)
    assert event['entry_date'] == days[3] and event['entry_quantity'] == 9000
    assert event['ledger'][0]['price'] == 12.024
    assert event['exit_date'] > event['entry_date']
    with pytest.raises(ValueError):
        module().image_replay(frame, days, policy=policy, bp=30)


def test_family_adds_four_tests_without_resetting_previous_46():
    old = pd.DataFrame(dict(cohort='old', policy=list(map(str, range(46))), p_value=.6))
    new = [dict(comparison_id=str(i), p_value=.1) for i in range(4)]
    result = module().testing_family(old, new)
    pd.testing.assert_frame_equal(result.iloc[:46][list(old)].reset_index(drop=True), old)
    assert len(result) == 50 and result.global_holm50.between(0, 1).all()


def test_branch_registry_contains_only_the_two_exits_and_two_costs():
    assert tuple(module().BRANCHES) == (('fixed20', 10), ('fixed20', 20), ('pure_flight60', 10), ('pure_flight60', 20))
