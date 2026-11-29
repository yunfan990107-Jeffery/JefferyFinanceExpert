import numpy as np
import pandas as pd
import pytest

from core.quant.research.attribution_study import industry_at_dates, matching_pairs, nonoverlapping, reporting_periods
from core.quant.data.repository import QuantRepository


def test_no_overlap_and_rejected_order_does_not_block_next_signal():
    dates = pd.bdate_range('2020-01-01', periods=5)
    events = pd.DataFrame({'signal_date': dates, 'entered': [False, True, True, True, True],
                           'exit_date': [pd.NaT, dates[3], dates[4], pd.NaT, pd.NaT]})
    selected = nonoverlapping(events, pd.Series(True, index=events.index))
    assert selected.tolist() == [True, True, False, True, False]


def test_historical_membership_excludes_exit_date_and_detects_overlap():
    dates = pd.Series(pd.to_datetime(['2020-01-01', '2021-01-01']))
    intervals = pd.DataFrame({'index_code': ['old', 'new'],
                              'in_date': pd.to_datetime(['2019-01-01', '2021-01-01']),
                              'out_date': pd.to_datetime(['2021-01-01', None])})
    assert industry_at_dates(dates, intervals).tolist() == ['old', 'new']
    with pytest.raises(ValueError):
        industry_at_dates(dates, pd.concat([intervals, intervals]))


def test_matching_never_uses_future_return_to_select_controls():
    frame = pd.DataFrame({'industry': ['a']*4, 'volatility': [1.]*4, 'liquidity': [1.]*4,
                           'B': [True, False, False, False], 'raw_hit': [True, False, False, True],
                           'net_return_pct': [1, np.nan, -100, 5]})
    left, right = matching_pairs(frame, 'B', 7)
    assert left.tolist() == [0]
    assert right[0] in [1, 2]
    frame['net_return_pct'] = 999
    assert matching_pairs(frame, 'B', 7)[1].tolist() == right.tolist()


def test_report_boundary_uses_calendar_and_actual_exit():
    dates = pd.bdate_range('2020-01-01', '2024-02-01')
    events = pd.DataFrame({'signal_date': pd.to_datetime(['2020-10-01','2020-10-01','2020-12-31','2024-01-31']),
                           'exit_date': pd.to_datetime(['2020-11-01','2021-01-02',None,None])})
    assert reporting_periods(events, dates, 20).tolist() == ['discovery','purged','purged','purged']


def test_repository_read_only_cannot_mutate(tmp_path):
    path = tmp_path / 'test.duckdb'
    writer = QuantRepository(path)
    writer.connection.execute('create table t (x int)')
    writer.close()
    reader = QuantRepository(path, read_only=True)
    try:
        assert reader.connection.execute('select count(*) from t').fetchone() == (0,)
        with pytest.raises(Exception, match='read-only'):
            reader.connection.execute('insert into t values (1)')
    finally:
        reader.close()


def test_cached_events_to_final_tables(tmp_path):
    from argparse import Namespace
    from core.quant.research.attribution_study import aggregate, summarize
    calendar = pd.bdate_range('2020-01-01', periods=60)
    frame = pd.DataFrame({'signal_date': np.repeat(calendar[:3], 2),
                          'ts_code': ['600000.SH', '600001.SH']*3,
                          'status': 'closed', 'period': 'discovery',
                          'B': [True, False]*3, 'D': [True, False]*3,
                          'strong': True, 'raw_hit': [True, False]*3,
                          'entered': True, 'net_return_pct': [2., 1.]*3,
                          'adjustment_changed': False,
                          'industry': 'industry', 'volatility': 1., 'liquidity': 1.})
    path = tmp_path/'batch.parquet'
    frame.to_parquet(path, index=False)
    market = pd.DataFrame({'market_daily_return_ew': .02}, index=calendar)
    args = Namespace(start='2020-01-01', end='2020-03-24', seed=7, bootstrap_samples=30)
    daily, matched = aggregate([str(path)], args, market, tmp_path)
    summarize(daily, matched, calendar, args, tmp_path)
    assert len(daily) == 12
    result = pd.read_csv(tmp_path/'comparisons.csv')
    assert result.loc[result.comparison.eq('D_minus_C') & result.outcome.eq('mean_net'), 'estimate'].iloc[0] == .5
    assert (tmp_path/'matching_coverage.csv').exists()


def test_resume_rejects_changed_labels_before_opening_database(tmp_path):
    import json
    from core.quant.research.attribution_resume import resume
    path = tmp_path/'manifest.json'
    path.write_text(json.dumps({'status': 'labels_complete', 'label_code_signature': 'changed'}))
    with pytest.raises(ValueError, match='dependencies changed'):
        resume(path)


def test_resume_rejects_incomplete_cache(tmp_path):
    import json
    from core.quant.research.attribution_resume import resume
    from core.quant.research.attribution_study import label_code_signature
    path = tmp_path/'manifest.json'
    path.write_text(json.dumps({'status': 'labels_complete', 'label_code_signature': label_code_signature(),
                               'cache': str(tmp_path), 'cache_batches': 1}))
    with pytest.raises(ValueError, match='batch count mismatch'):
        resume(path)
