import importlib

import pandas as pd
import pytest

from tests.strategy_three.test_signals import confirmation_frame


def module():
    try:
        return importlib.import_module('core.strategy_three.strict12_confirmation')
    except ModuleNotFoundError:
        pytest.fail('fixed-twelve setup confirmation adapter not implemented')


def frame():
    f, days = confirmation_frame()
    f['ts_code'] = '600000.SH'
    f['strict12_proxy'] = False
    f.loc[0, 'strict12_proxy'] = True
    for c in ('c12_risk', 'research_eligible', 'is_tradable'):
        f[c] = True
    f['is_st_approx'] = False
    return f, days


def test_recovery_keeps_setup_and_confirm_dates_distinct():
    f, days = frame()
    hits, setups = module().confirmed_entries(f, days, mode='recovery')
    h = hits.loc[hits.hit].iloc[0]
    assert h.trade_date == days[2].date() and h.setup_date == days[0].date() and h.setup_age == 2
    assert len(setups) == 1 and setups.iloc[0].formed_confirmation


def test_b2_uses_frozen_strict_volume_and_wick_boundaries():
    f, days = frame()
    assert not module().confirmed_entries(f, days, mode='b2_proxy')[0].hit.any()
    f.loc[2, 'volume_shares'] = 181.
    h = module().confirmed_entries(f, days, mode='b2_proxy')[0]
    assert h.loc[h.hit, 'trade_date'].tolist() == [days[2].date()]


def test_repeated_setup_does_not_extend_old_clock_or_replace_anchor():
    f, days = frame()
    f.loc[1, 'strict12_proxy'] = True
    hits, setups = module().confirmed_entries(f, days, mode='recovery')
    assert hits.loc[hits.hit, 'setup_date'].tolist() == [days[0].date()]
    assert setups.formed_confirmation.tolist() == [True, False]


def test_confirmation_requires_visible_risk_and_does_not_use_future_rows():
    f, days = frame()
    f.loc[2, 'c12_risk'] = False
    hits, _ = module().confirmed_entries(f, days, mode='recovery')
    assert hits.loc[hits.hit, 'trade_date'].tolist() == [days[3].date()]
    prefix, _ = module().confirmed_entries(f.iloc[:4], days[:4], mode='recovery')
    pd.testing.assert_frame_equal(hits.iloc[:4].reset_index(drop=True), prefix)


def test_setup_low_break_and_market_calendar_gap_invalidate():
    f, days = frame()
    f.loc[1, 'continuous_low'] = 9.
    assert not module().confirmed_entries(f, days, mode='recovery')[0].hit.any()
    f, days = frame()
    f = f.iloc[[0, 6, 7]]
    assert not module().confirmed_entries(f, days, mode='recovery')[0].hit.any()


def test_cutoff_preserves_unconfirmed_preparations_without_early_execution():
    f, days = frame()
    h, setups = module().confirmed_entries(f, days, mode='recovery', cutoff=days[1].date())
    assert not h.hit.any() and len(setups) == 1
    assert setups.iloc[0].window_incomplete_at_cutoff
    assert not setups.iloc[0].formed_confirmation
