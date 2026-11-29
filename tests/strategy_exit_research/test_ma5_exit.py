from datetime import date, timedelta
from types import SimpleNamespace

import pandas as pd
import pytest

from core.strategy_exit_research.ma5_study import MA5Exit, SNAPSHOT, freeze, two_below_dates


def day(n):
    return date(2025, 1, 1) + timedelta(days=n)


def rules(values, *, stop=None, suspended=()):
    bars = pd.DataFrame([
        dict(ts_code='A', trade_date=day(i), close=v, continuous_close=v, ma5=m,
             is_suspended=i in suspended)
        for i, (v, m) in enumerate(values)
    ])
    return MA5Exit(two_below_dates(bars), stop)


def decision(policy, n, *, entry=0, close=9.0, st=False, suspended=False):
    return policy.should_exit('A', day(n), SimpleNamespace(last_buy_date=day(entry), average_cost=10),
                              dict(close=close, is_st_approx=st, is_suspended=suspended))


def test_first_break_then_second_break():
    policy = rules([(10, 10), (9, 10), (9, 10)])
    assert decision(policy, 1) is None
    assert decision(policy, 2) == 'ma5_two_closes'


@pytest.mark.parametrize('recovered', [10, 11])
def test_recovery_resets(recovered):
    policy = rules([(9, 10), (recovered, 10), (9, 10), (9, 10)])
    assert decision(policy, 1) is None
    assert decision(policy, 2) is None
    assert decision(policy, 3) == 'ma5_two_closes'


def test_entry_day_counts_but_pre_entry_does_not():
    policy = rules([(9, 10)] * 4)
    assert decision(policy, 1, entry=1) is None
    assert decision(policy, 2, entry=1) == 'ma5_two_closes'
    assert decision(policy, 3, entry=3) is None


def test_suspension_and_missing_quotes_do_not_count():
    policy = rules([(9, 10), (9, 10), (float('nan'), 10), (9, 10)], suspended=(1,))
    assert decision(policy, 1, suspended=True) is None
    assert decision(policy, 2) is None
    assert decision(policy, 3) == 'ma5_two_closes'


def test_unknown_ma_does_not_manufacture_continuity():
    policy = rules([(9, 10), (9, float('nan')), (9, 10), (9, 10)])
    assert decision(policy, 2) is None
    assert decision(policy, 3) == 'ma5_two_closes'


def test_risk_exit_and_no_time_cap():
    values = [(11, 10)] * 32 + [(9, 10)] * 2
    pure, with_stop = rules(values), rules(values, stop=.07)
    assert decision(pure, 31, close=11) is None
    assert decision(pure, 32, close=9.2) is None
    assert decision(with_stop, 32, close=9.2) == 'stop_loss'
    assert decision(with_stop, 33, close=9.2) == 'stop_loss'
    assert decision(pure, 31, close=11, st=True) == 'st_approx'


def test_causal_and_separate_per_stock():
    bars = pd.DataFrame([
        dict(ts_code=code, trade_date=day(i), close=v, continuous_close=v, ma5=10,
             is_suspended=False)
        for i in range(4) for code, v in [('A', 9), ('B', 11 if i != 0 else 9)]
    ])
    prefix = bars[bars.trade_date <= day(2)]
    assert two_below_dates(prefix) == {k: v for k, v in two_below_dates(bars).items() if k[1] <= day(2)}
    assert two_below_dates(prefix) == {('A', day(1)): day(0), ('A', day(2)): day(1)}


def test_snapshot_and_archived_controls_share_research_run():
    ids = freeze()
    assert str(SNAPSHOT/'context.json') in ids
    assert all(str(SNAPSHOT.parent/f'D23_slip{bp}'/'complete.json') in ids for bp in (10, 20))
