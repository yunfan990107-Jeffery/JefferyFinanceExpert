import importlib

import pandas as pd
import pytest

from tests.strategy_three.test_strict12_account import inputs


def module():
    try:
        return importlib.import_module('core.strategy_three.strict12_confirm_study')
    except ModuleNotFoundError:
        pytest.fail('registered real-price confirmation study not implemented')


def test_confirmation_buys_after_confirmation_not_at_preparation_price():
    days, frame = inputs(70)
    frame.loc[2, ['close', 'continuous_close']] = 11.
    frame.loc[3, 'open'] = 12.
    engine = module().confirmation_replay(frame, days, bp=10)
    event = engine.event_policy(days[2], 'pure_flight60')
    assert event['entry_date'] == days[3]
    assert event['entry_quantity'] == 9000  # whole lots sized from confirm close 11
    assert event['ledger'][0]['price'] == 12.012
    with pytest.raises(ValueError):
        module().confirmation_replay(frame, days, bp=30)


def test_new_family_keeps_previous_thirty_eight_tests():
    old = pd.DataFrame(dict(cohort=['prior'] * 38, policy=list(map(str, range(38))), p_value=[.5] * 38))
    new = [dict(comparison_id=str(i), p_value=.2) for i in range(4)]
    family = module().testing_family(old, new)
    pd.testing.assert_frame_equal(family.iloc[:38][list(old)].reset_index(drop=True), old)
    assert len(family) == 42 and family.global_holm42.between(0, 1).all()
    with pytest.raises(ValueError):
        module().testing_family(old, new[:3])
