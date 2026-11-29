from datetime import date, timedelta

import numpy as np
import pandas as pd
import pytest


def test_requests_include_rejected_targets_and_deduplicate_controls():
    from core.strategy_three.controls import control_requests
    day = date(2024, 1, 2)
    targets = pd.DataFrame([
        dict(policy='legacy_v2_h10', ts_code='a', signal_date=day, status='rejected'),
        dict(policy='wave_confirm_h10', ts_code='b', signal_date=day, status='closed'),
        dict(policy='preparation_h20', ts_code='c', signal_date=day, status='closed'),
    ])
    matches = pd.DataFrame([
        dict(variant='legacy_v2', ts_code='a', trade_date=day, matched=True,
             control_0='x', control_1='y', control_2='z'),
        dict(variant='wave_confirm', ts_code='b', trade_date=day, matched=True,
             control_0='x', control_1='y', control_2='w'),
    ])
    result = control_requests(targets, matches)
    assert sorted(result.ts_code) == ['w', 'x', 'y', 'z']
    assert result.horizon.eq(10).all() and result.exit_mode.eq('fixed').all()


def fixture_pairs():
    day = date(2024, 1, 2)
    targets = pd.DataFrame([
        dict(policy='wave_confirm_h10', ts_code='a', signal_date=day, status='closed',
             entry_quantity=100, return_10=.10, return_20=.098, mark_return_10=np.nan, mark_return_20=np.nan),
        dict(policy='wave_confirm_h10', ts_code='b', signal_date=day, status='rejected',
             entry_quantity=0, return_10=np.nan, return_20=np.nan, mark_return_10=np.nan, mark_return_20=np.nan),
    ])
    matches = pd.DataFrame([
        dict(variant='wave_confirm', ts_code='a', trade_date=day, matched=True,
             control_0='x', control_1='y', control_2='z'),
    ])
    controls = pd.DataFrame([
        dict(ts_code='x', signal_date=day, horizon=10, exit_mode='fixed', status='closed',
             return_10=.03, return_20=.028, mark_return_10=np.nan, mark_return_20=np.nan),
        dict(ts_code='y', signal_date=day, horizon=10, exit_mode='fixed', status='rejected',
             return_10=np.nan, return_20=np.nan, mark_return_10=np.nan, mark_return_20=np.nan),
        dict(ts_code='z', signal_date=day, horizon=10, exit_mode='fixed', status='open_end',
             return_10=np.nan, return_20=np.nan, mark_return_10=-.06, mark_return_20=-.062),
    ])
    return targets, matches, controls


def test_pair_points_keep_reject_open_and_unmatched_not_zero():
    from core.strategy_three.controls import pair_outcomes
    result = pair_outcomes(*fixture_pairs()).set_index('ts_code')
    assert result.loc['a', 'control_point_10'] == pytest.approx(-.01)
    assert result.loc['a', 'increment_10'] == pytest.approx(.11)
    assert result.loc['a', 'increment_loss100_10'] == pytest.approx(.10-(.03-1)/3)
    assert not result.loc['a', 'clean_pair'] and result.loc['a', 'control_open']
    assert result.loc['a', 'control_fill_rate'] == pytest.approx(2/3)
    assert result.loc['b', 'target_point_10'] == 0
    assert pd.isna(result.loc['b', 'increment_10'])


def test_missing_control_and_duplicate_keys_fail_closed():
    from core.strategy_three.controls import pair_outcomes
    targets, matches, controls = fixture_pairs()
    with pytest.raises(ValueError, match='duplicate'):
        pair_outcomes(targets, matches, pd.concat([controls, controls.iloc[:1]]))
    result = pair_outcomes(targets, matches, controls.iloc[:2]).set_index('ts_code')
    assert pd.isna(result.loc['a', 'increment_10'])
    assert not result.loc['a', 'clean_pair']


def test_market_state_uses_market_calendar_and_is_prefix_invariant():
    from core.strategy_three.controls import market_states
    calendar = [date(2024, 1, 1)+timedelta(days=i) for i in range(9)]
    daily = pd.DataFrame(dict(trade_date=calendar, breadth=[.2, .3, .4, .3, .4, .5, .6, .4, .6]))
    result = market_states(daily, calendar)
    assert result.loc[4, 'scene'] == 'unknown'
    assert result.loc[5, 'scene'] == 'low__improving'
    assert result.loc[6, 'scene'] == 'high__improving'
    assert result.loc[7, 'scene'] == 'low__nonimproving'
    pd.testing.assert_frame_equal(result.iloc[:7], market_states(daily.iloc[:7], calendar[:7]))
    missing = market_states(daily.drop(index=1), calendar)
    assert missing.loc[6, 'scene'] == 'unknown'


def test_zero_case_policies_and_scenes_are_preserved():
    from core.strategy_three.controls import evaluate, pair_outcomes
    frame = pair_outcomes(*fixture_pairs())
    frame['scene'] = 'low__improving'
    calendar = [date(2024, 1, 2)+timedelta(days=i) for i in range(40)]
    summary, annual = evaluate(frame, calendar)
    assert len(summary) == 18  # three policies x all/four scenes/unknown
    assert len(annual) == 18*11
    row = summary.loc[(summary.policy == 'preparation_h10') & (summary.scene == 'all')].iloc[0]
    assert row.attempts == 0 and row.p_value == 1 and not row.research_queue_pass
    assert not summary.research_queue_pass.any()
