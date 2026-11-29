from datetime import date
import importlib

import numpy as np
import pandas as pd
import pytest


def module():
    try:
        return importlib.import_module('core.strategy_three.b23_signals')
    except ModuleNotFoundError:
        pytest.fail('B2/B3 causal census signals not implemented')


def frame():
    days = pd.bdate_range('2020-01-01', periods=35)
    f = pd.DataFrame(dict(ts_code='600000.SH', trade_date=days.date,
        continuous_open=10., continuous_close=10., continuous_high=10.2, continuous_low=9.8,
        volume_shares=100., prior_volume5=100., white_line=9.8, yellow_line=9.5,
        j_value=40., daily_return=0., strict12_proxy=False, c12_risk=True,
        is_entry_eligible=True, is_tradable=True, research_eligible=True, is_st_approx=False,
        industry_count=10, industry_mean_return=.01, industry_up_share=.6))
    f.loc[20, 'strict12_proxy'] = True
    # Shadow=.3/.8=.375: passes user's half-range but not old proxy's third.
    f.loc[21, ['continuous_open', 'continuous_close', 'continuous_high', 'continuous_low',
               'volume_shares', 'daily_return']] = [10.1, 10.6, 10.9, 10.1, 150., .04]
    f.loc[23, ['continuous_open', 'continuous_close', 'continuous_high', 'continuous_low',
               'volume_shares', 'daily_return']] = [10.6, 11.2, 11.3, 10.5, 200., .03]
    return f, days


def test_user_b2_inclusive_volume_and_half_range_not_old_proxy():
    f, days = frame()
    result = module().build_b23(f, days)
    assert result.b2_hit.sum() == 1 and result.loc[21, 'b2_hit']
    assert result.loc[21, 'b2_setup_date'] == days[20].date()
    assert result.loc[21, 'b2_setup_age'] == 1
    f.loc[21, 'volume_shares'] = 149.
    assert not module().build_b23(f, days).loc[21, 'b2_hit']


def test_three_market_days_excludes_today_and_does_not_expand_for_missing_quotes():
    f, days = frame()
    f['strict12_proxy'] = False
    f.loc[18, 'strict12_proxy'] = True
    assert module().build_b23(f, days).loc[21, 'b2_hit']
    f.loc[18, 'strict12_proxy'] = False
    f.loc[17, 'strict12_proxy'] = True
    assert not module().build_b23(f.drop(index=[18, 19]), days).b2_hit.any()
    f['strict12_proxy'] = False
    f.loc[21, 'strict12_proxy'] = True
    assert not module().build_b23(f, days).loc[21, 'b2_hit']


def test_half_shadow_boundary_and_risk_are_rejected():
    f, days = frame()
    f.loc[21, 'continuous_high'] = 11.1
    assert not module().build_b23(f, days).loc[21, 'b2_hit']
    f, days = frame()
    f.loc[21, 'c12_risk'] = False
    assert not module().build_b23(f, days).b2_hit.any()


def test_b3_breakout_excludes_today_and_keeps_causal_parent_chain():
    f, days = frame()
    result = module().build_b23(f, days)
    assert result.b3_hit.sum() == 1 and result.loc[23, 'b3_hit']
    assert result.loc[23, 'prior_high20'] == pytest.approx(10.9)
    assert result.loc[23, 'b3_b2_date'] == days[21].date()
    assert result.loc[23, 'b3_setup_date'] == days[20].date()
    assert result.loc[23, 'b3_b2_age'] == 2
    f.loc[23, 'continuous_close'] = 10.9
    assert not module().build_b23(f, days).b3_hit.any()


@pytest.mark.parametrize('field,value', [('industry_count', 4), ('industry_up_share', .5),
    ('industry_mean_return', 0.), ('industry_mean_return', np.nan), ('volume_shares', 199.)])
def test_b3_rejects_missing_sector_consensus_and_insufficient_volume(field, value):
    f, days = frame()
    f.loc[23, field] = value
    assert not module().build_b23(f, days).b3_hit.any()


def test_prefix_causality_and_warmup_high_are_used():
    f, days = frame()
    all_rows = module().build_b23(f, days)
    prefix = module().build_b23(f.iloc[:24], days[:24])
    pd.testing.assert_frame_equal(all_rows.iloc[:24].reset_index(drop=True), prefix)
    # A past high before evaluation must still prevent an early false breakout.
    current = f.iloc[20:].reset_index(drop=True)
    history = f.iloc[:20][['ts_code', 'trade_date', 'continuous_high', 'volume_shares']].copy()
    history.loc[19, 'continuous_high'] = 20.
    result = module().build_b23(current, days, history=history)
    assert result.loc[3, 'prior_high20'] == 20. and not result.b3_hit.any()


def test_b3_cannot_use_same_day_b2_and_repeated_b2_are_opportunities_not_adds():
    f, days = frame()
    f.loc[23, ['daily_return', 'j_value']] = [.04, 40.]
    r = module().build_b23(f, days)
    assert r.loc[23, 'b2_hit'] and r.loc[23, 'b3_b2_date'] == days[21].date()
    f.loc[21, 'volume_shares'] = 100.
    assert not module().build_b23(f, days).loc[23, 'b3_hit']


def test_new_columns_cannot_contain_future_outcomes():
    f, days = frame()
    with pytest.raises(ValueError, match='label'):
        module().build_b23(f.assign(return_20=.5), days)


def test_industry_annual_partitions_are_not_assumed_to_match_stock_batches():
    m = importlib.import_module('core.strategy_three.b23_census')
    assert hasattr(m, 'validate_part_layout'), 'partition layout validation missing'
    m.validate_part_layout([None] * 55, [None] * 55, [None] * 55, [None] * 11)
    with pytest.raises(ValueError):
        m.validate_part_layout([None] * 54, [None] * 55, [None] * 55, [None] * 11)


def test_b3_twenty_market_day_window_does_not_extend_with_missing_quotes():
    f, _ = frame()
    days = pd.bdate_range('2020-01-01', periods=55)
    f = f.reindex(range(55)).ffill()
    for field in ('strict12_proxy', 'c12_risk', 'is_entry_eligible', 'is_tradable', 'research_eligible', 'is_st_approx'):
        f[field] = f[field].astype(bool)
    f['trade_date'] = days.date
    f.loc[23, ['continuous_close', 'continuous_high', 'volume_shares']] = [10., 10.2, 100.]
    f.loc[41, ['continuous_close', 'continuous_high', 'volume_shares']] = [11.2, 11.3, 200.]
    r = module().build_b23(f.drop(index=[24, 25, 26]), days)
    hit = r.loc[r.trade_date.eq(days[41].date())].iloc[0]
    assert hit.b3_hit and hit.b3_b2_age == 20
    f.loc[41, ['continuous_close', 'continuous_high', 'volume_shares']] = [10., 10.2, 100.]
    f.loc[42, ['continuous_close', 'continuous_high', 'volume_shares']] = [11.2, 11.3, 200.]
    assert not module().build_b23(f.drop(index=[24, 25, 26]), days).b3_hit.any()
