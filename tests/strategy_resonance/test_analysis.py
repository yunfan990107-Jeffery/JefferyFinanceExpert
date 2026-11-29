from importlib import import_module

import pandas as pd


def test_matches_use_signal_features_not_future_returns_or_status():
    fn = import_module('core.strategy_resonance.analysis').match_controls
    f = pd.DataFrame({'ts_code': ['A', 'B', 'C'], 'signal_date': [pd.Timestamp('2020-01-02').date()]*3,
        'industry': 'sector', 'H1': [True, False, False],
        'rank_pct': [.5, .51, .8], 'vol20_pct': [.5, .51, .8], 'depth_pct': [.5, .51, .8],
        'net_return': [1., -1., 0.], 'status': ['closed', 'rejected', 'closed']})
    a = fn(f, 'H1')
    b = fn(f.assign(net_return=[-1., 1., 2.], status='open'), 'H1')
    pd.testing.assert_frame_equal(a, b)
    assert a.iloc[0].control_code == 'B'
    assert a.weight.sum() == 1.


def test_testing_family_reserves_unused_account_slots():
    fn = import_module('core.strategy_resonance.analysis').testing_family
    old = pd.DataFrame({'account': list('abcd'), 'p_centered': [.2]*4})
    new = pd.DataFrame([{'hypothesis': h, 'slippage_bp': bp, 'metric': metric, 'p_value': 1.}
        for h in ['H1', 'H2', 'H3', 'H4', 'H5'] for bp in [10, 20] for metric in ['mean', 'win']])
    got = fn(old, new)
    assert len(got) == 40
    assert got.loc[got.phase.eq('account_reserved'), 'p_value'].eq(1).all()
