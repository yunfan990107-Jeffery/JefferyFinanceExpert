from datetime import date

import numpy as np
import pandas as pd
import pytest


def inputs():
    days = [date(2021, 1, 4), date(2021, 1, 5)]
    ranked = pd.DataFrame(dict(ts_code=['000001.SZ']*2, trade_date=days,
                               entry_hit=[True, True], rank_score=[.8, .4]))
    bars = ranked[['ts_code', 'trade_date']].assign(
        close=[10., 11.], continuous_high=[110., 120.],
        continuous_low=[90., 100.], continuous_close=[100., 110.])
    features = bars.assign(is_red=[False, True], observed_history=[200, 201])
    return ranked, bars, features


def test_exact_signal_date_join_never_uses_next_day():
    from core.strategy_two.double5_complement import attach_brick
    ranked, bars, features = inputs()
    result = attach_brick(ranked, bars, features)
    assert result.brick_state.tolist() == ['nonred', 'red']
    pd.testing.assert_series_equal(result.rank_score, ranked.rank_score)


def test_missing_or_insufficient_history_is_unknown_not_green():
    from core.strategy_two.double5_complement import attach_brick
    ranked, bars, features = inputs()
    features.loc[1, 'observed_history'] = 113
    result = attach_brick(ranked, bars, features.iloc[1:])
    assert result.brick_state.tolist() == ['unknown', 'unknown']


def test_duplicate_features_or_mismatching_prices_fail_closed():
    from core.strategy_two.double5_complement import attach_brick
    ranked, bars, features = inputs()
    with pytest.raises(ValueError, match='duplicate'):
        attach_brick(ranked, bars, pd.concat([features, features.iloc[:1]]))
    features.loc[0, 'continuous_high'] += 1
    with pytest.raises(ValueError, match='price'):
        attach_brick(ranked, bars, features)


def test_filter_only_changes_entry_hit_and_never_mutates_source():
    from core.strategy_two.double5_complement import attach_brick, filter_ranked
    ranked, bars, features = inputs()
    frame = attach_brick(ranked, bars, features)
    before = frame.copy(deep=True)
    assert filter_ranked(frame, 'red_only').entry_hit.tolist() == [False, True]
    assert filter_ranked(frame, 'nonred_only').entry_hit.tolist() == [True, False]
    pd.testing.assert_frame_equal(filter_ranked(frame, 'baseline'), frame)
    pd.testing.assert_frame_equal(frame, before)
    frame.loc[1, 'entry_hit'] = False
    assert not filter_ranked(frame, 'red_only').entry_hit.any()


def test_group_statistics_count_only_closed_trades_and_keep_unknown():
    from core.strategy_two.double5_complement import episode_groups
    trades = pd.DataFrame(dict(brick_state=['red', 'red', 'nonred', 'unknown'],
        return_pct=[5., -2., 1., -3.], net_pnl=[50., -20., 10., -30.],
        exit_reason=['max_holding_days', 'stop_loss', 'max_holding_days', 'stop_loss']))
    rows = episode_groups(trades).set_index('brick_state')
    assert rows.loc['red', 'closed_trades'] == 2
    assert rows.loc['red', 'win_rate'] == .5
    assert rows.loc['red', 'mean_return_pct'] == 1.5
    assert rows.loc['unknown', 'closed_trades'] == 1
    assert rows.loc['red', 'payoff_ratio'] == 2.5


def test_block_difference_preserves_same_day_groups_and_is_reproducible():
    from core.strategy_two.double5_complement import group_difference
    days = pd.date_range('2021-01-04', periods=10, freq='B')
    trades = pd.DataFrame(dict(signal_date=np.repeat(days, 2),
        brick_state=['red', 'nonred']*10, return_pct=[3., 1.]*10))
    a = group_difference(trades, days, samples=100, block=3)
    b = group_difference(trades.sample(frac=1, random_state=2), days, samples=100, block=3)
    assert a == b
    assert a['difference_pp'] == pytest.approx(2.)
    assert a['ci_low_pp'] == pytest.approx(2.)


def test_future_features_do_not_change_historical_states():
    from core.strategy_two.double5_complement import attach_brick
    ranked, bars, features = inputs()
    a = attach_brick(ranked.iloc[:1], bars, features)
    features.loc[1, 'is_red'] = False
    b = attach_brick(ranked.iloc[:1], bars, features)
    pd.testing.assert_frame_equal(a, b)


def test_only_exact_previously_reviewed_audit_correction_is_allowed(tmp_path):
    from core.strategy_two.double5_complement import verify_dependency_hashes
    from core.strategy_two.verify import AUDIT_ONLY_CORRECTION
    path = 'core/strategy_two/inputs.py'
    proof = verify_dependency_hashes({path: AUDIT_ONLY_CORRECTION[0]})
    assert proof['reviewed_audit_correction'] == [path]
    assert proof['current_hashes'][path] == AUDIT_ONLY_CORRECTION[1]
    with pytest.raises(ValueError, match='dependency drift'):
        verify_dependency_hashes({path: 'unreviewed-hash'})
