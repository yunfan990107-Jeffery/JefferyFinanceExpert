import importlib

import pandas as pd
import pytest


def study():
    try:
        return importlib.import_module('core.strategy_three.profit_study')
    except ModuleNotFoundError:
        pytest.fail('profit isolation analysis not implemented')


def inputs():
    from tests.strategy_three.test_exit_replay import engine
    from tests.strategy_two.test_execution import sample
    from core.strategy_three.profit_rules import ProfitReplay, POLICIES
    base = engine(sample(80))
    new = ProfitReplay(base.frame, base.calendar, entry_notional=10_000)
    events, controls = [], []
    for cohort in ('strict_plus_v2', 'strict_four'):
        for policy in POLICIES:
            events.append(dict(cohort=cohort, **new.event_policy(base.calendar[0], policy)))
        for policy in ('fixed20', 'fixed60'):
            controls.append(dict(cohort=cohort, **base.event_policy(base.calendar[0], policy)))
    family = pd.DataFrame([dict(cohort='old', policy=f'old_{i}', p_value=1.) for i in range(22)])
    return pd.DataFrame(events), pd.DataFrame(controls), base.calendar, family


def test_analysis_uses_same_horizon_control_and_preserves_entire_test_family():
    module = study()
    events, controls, calendar, family = inputs()
    # Deliberately change only fixed20's label, never the fixed60 primary control.
    controls.loc[controls.policy.eq('fixed20'), 'return_10'] = -.5
    summary, annual, paired, tests = module.analyze(events, controls, calendar, family)
    assert len(summary) == 16 and len(annual) == 176 and len(tests) == 34
    assert (paired.increment_10 == 0).all()
    assert (paired.increment_vs_h20 > .4).all()
    assert not summary.candidate_pass.any()
    assert tests.iloc[:22].policy.tolist() == family.policy.tolist()
    assert tests.global_holm_34.between(0, 1).all()


def test_missing_or_duplicate_common_control_is_not_silently_dropped():
    module = study()
    events, controls, calendar, family = inputs()
    with pytest.raises(ValueError, match='control'):
        module.analyze(events, controls.iloc[1:], calendar, family)
    with pytest.raises(ValueError, match='control'):
        module.analyze(events, pd.concat([controls, controls.iloc[:1]]), calendar, family)


def test_baseline_parity_checks_ledger_as_well_as_return():
    module = study()
    from copy import deepcopy
    _, controls, _, _ = inputs()
    expected = controls.iloc[0].to_dict()
    actual = deepcopy(expected)
    module.assert_parity(actual, expected)
    actual['ledger'][0]['quantity'] += 100
    with pytest.raises(AssertionError):
        module.assert_parity(actual, expected)


def test_rejected_entry_null_dates_survive_parquet_representation():
    module = study()
    module.assert_parity({'entry_date': None, 'exit_date': None, 'return_10': float('nan')},
                         {'entry_date': pd.NaT, 'exit_date': pd.NaT, 'return_10': float('nan')})
