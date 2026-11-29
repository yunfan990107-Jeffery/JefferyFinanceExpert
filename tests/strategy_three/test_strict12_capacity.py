import importlib

import numpy as np
import pandas as pd
import pytest

from tests.strategy_three.test_strict12_account import inputs, run


def module():
    try:
        return importlib.import_module('core.strategy_three.strict12_capacity')
    except ModuleNotFoundError:
        pytest.fail('registered capacity diagnosis not implemented')


def test_exact_registered_matrix_and_no_capacity_seed_search():
    specs = module().account_specs()
    assert len(specs) == len({s['name'] for s in specs}) == 16
    assert {(s['entry'], s['policy'], s['bp'], s['max_positions']) for s in specs} == {
        (e, p, b, n) for e in ('strict12', 'weekly_risk')
        for p in ('fixed20', 'pure_flight60') for b in (10, 20) for n in (30, 100)}
    assert all(s['weight'] == 1 / s['max_positions'] for s in specs)


@pytest.mark.parametrize('n', [30, 100])
def test_more_positions_are_real_funded_whole_lots_not_scaled_event_returns(n):
    days, frame = inputs(8, tuple(f'600{i:03}.SH' for i in range(n + 5)))
    spec = next(s for s in module().account_specs() if s['entry'] == 'strict12' and
                s['policy'] == 'fixed20' and s['bp'] == 10 and s['max_positions'] == n)
    a = module().make_account(spec, days)
    for d, g in frame.groupby('trade_date'):
        a.step(d, g.set_index('ts_code', drop=False))
    assert max(r['positions'] for r in a.nav) == n
    assert min(r['cash'] for r in a.nav) >= 0
    assert len(a.fills) == n and all(f['quantity'] % 100 == 0 for f in a.fills)
    # Target weight is measured at the observed signal close, not the later
    # slipped fill. Cash reservation separately covers those execution costs.
    assert all(frame.close.iloc[0] * f['quantity'] <= 1e6 / n for f in a.fills)


def test_factory_retains_reference_semantics_prefix_and_stress_repricing():
    days, frame = inputs(30)
    factory = module().make_account
    spec = dict(name='reference', entry='strict12', policy='fixed20', bp=10,
                max_positions=10, weight=.1)
    a = factory(spec, days)
    prefix = factory(spec, days[:8])
    stress = factory(dict(spec, bp=20), days)
    for d, g in frame.groupby('trade_date'):
        bars = g.set_index('ts_code', drop=False)
        a.step(d, bars)
        stress.step(d, bars)
        if d in days[:8]:
            prefix.step(d, bars)
    old = run(frame, days)
    assert a.nav == old.nav and a.fills == old.fills
    assert a.nav[:8] == prefix.nav
    assert a.fills[0]['quantity'] == stress.fills[0]['quantity']
    assert a.fills[0]['price'] < stress.fills[0]['price']
    with pytest.raises(ValueError, match='weight'):
        factory(dict(spec, max_positions=30), days)


def test_extended_family_preserves_previous_eighteen_pvalues():
    previous = pd.DataFrame(dict(cohort=['old'] * 18, policy=list(map(str, range(18))),
                                 p_value=np.linspace(.01, .9, 18)))
    comparisons = [dict(comparison_id=f'new{i}', p_value=.1) for i in range(16)]
    result = module().testing_family(previous, comparisons)
    assert len(result) == 34
    pd.testing.assert_frame_equal(result.iloc[:18][list(previous)].reset_index(drop=True), previous)
    assert result.global_holm34.between(0, 1).all()
    with pytest.raises(ValueError, match='16'):
        module().testing_family(previous, comparisons[:15])
