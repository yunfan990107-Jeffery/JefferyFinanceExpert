from importlib import import_module

import pandas as pd
import pytest


def module():
    return import_module('core.strategy_resonance.labels')


def panel():
    days = pd.bdate_range('2026-07-01', periods=12).date
    p = pd.DataFrame({'ts_code': '000001.SZ', 'trade_date': days,
                      'red': False, 'flip': False, 'b1': False, 'b2': False})
    p[['red', 'flip', 'b1', 'b2']] = p[['red', 'flip', 'b1', 'b2']].astype('boolean')
    return days, p


def test_missing_implementation_is_an_assertion_failure():
    from importlib.util import find_spec
    assert find_spec('core.strategy_resonance') is not None, 'resonance implementation missing'


def test_same_day_is_not_historical_and_h1_h2_disjoint():
    days, p = panel()
    p.loc[6, ['red', 'flip', 'b1', 'b2']] = True
    r = module().stock_labels(p, days).set_index('trade_date')
    assert bool(r.loc[days[6], 'H1']) and not bool(r.loc[days[6], 'H2'])
    assert not bool(r.loc[days[6], 'H3']) and bool(r.loc[days[6], 'H4'])
    assert not bool(r.loc[days[6], 'H5'])
    assert bool(r.loc[days[7], 'H3']) and bool(r.loc[days[7], 'H5'])


def test_market_window_does_not_stretch_over_missing_quotes():
    days, p = panel()
    p.loc[1, ['flip', 'b1', 'b2']] = True
    p.loc[7, 'red'] = True
    p = p.drop(index=[2, 3, 4, 5, 6])
    r = module().stock_labels(p, days).set_index('trade_date')
    assert not bool(r.loc[days[7], 'H2'])
    assert not bool(r.loc[days[7], 'H3']) and not bool(r.loc[days[7], 'H5'])


def test_lookback_boundaries_source_dates_and_unknown_not_false():
    days, p = panel()
    p.loc[1, ['flip', 'b1', 'b2']] = True
    p.loc[4:, 'red'] = True
    r = module().stock_labels(p, days).set_index('trade_date')
    assert bool(r.loc[days[4], 'H2']) and not bool(r.loc[days[5], 'H2'])
    assert bool(r.loc[days[6], 'H3']) and r.loc[days[6], 'H3_source_date'] == days[1]
    assert not bool(r.loc[days[7], 'H3'])
    assert pd.isna(r.loc[days[0], 'H3'])
    p.loc[6, 'b2'] = None
    r = module().stock_labels(p, days).set_index('trade_date')
    assert pd.isna(r.loc[days[6], 'H4']) and pd.isna(r.loc[days[7], 'H5'])


def test_july_cutoff_is_not_used_for_image_b2_and_prefix_invariance():
    days, p = panel()
    p.loc[8, ['b2', 'red', 'flip']] = True
    full = module().stock_labels(p, days)
    assert bool(full.iloc[8].H4)
    pd.testing.assert_frame_equal(full.iloc[:9].reset_index(drop=True),
        module().stock_labels(p.iloc[:9], days).reset_index(drop=True))


def test_duplicate_or_outcome_columns_rejected():
    days, p = panel()
    with pytest.raises(ValueError, match='duplicate'):
        module().stock_labels(pd.concat([p, p.iloc[:1]]), days)
    with pytest.raises(ValueError, match='outcome'):
        module().stock_labels(p.assign(future_return=1), days)


def test_price_identity_and_missing_signal_are_not_silently_merged():
    _, p = panel()
    wanted = p[['ts_code', 'trade_date']].iloc[5:8].copy()
    prices = wanted.assign(close=10., continuous_close=20.)
    labels = prices.copy()
    assert len(module().join_candidates(wanted, prices, labels)) == 3
    labels.loc[labels.index[0], 'close'] = 11.
    with pytest.raises(ValueError, match='price'):
        module().join_candidates(wanted, prices, labels)
    with pytest.raises(ValueError, match='missing'):
        module().join_candidates(wanted, prices, labels.iloc[:1])
