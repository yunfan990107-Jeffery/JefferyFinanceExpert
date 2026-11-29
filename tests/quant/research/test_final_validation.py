"""Fixed final-audit definitions; no parameter search or production changes."""
from datetime import date

import numpy as np
import pandas as pd
import pytest


def test_index_diagnostic_uses_previous_exposure_not_todays_exposure():
    from core.quant.research.final_validation import index_diagnostic
    dates = pd.date_range('2021-01-04', periods=3)
    curve = pd.DataFrame({'trade_date': dates, 'equity': [1e6]*3})
    exposures = pd.DataFrame({'trade_date': dates, 'exposure': [0., 1., 0.]})
    prices = pd.Series([100., 110., 99.], index=dates)
    result = index_diagnostic(curve, exposures, prices)
    np.testing.assert_allclose(result.equity, [1e6, 1e6, 900000.])
    with pytest.raises(ValueError, match='calendar'):
        index_diagnostic(curve, exposures.iloc[:2], prices)
    with pytest.raises(ValueError, match='benchmark'):
        index_diagnostic(curve, exposures, prices.iloc[:2])


def test_index_diagnostic_accepts_only_the_engine_flat_initialisation_row():
    from core.quant.research.final_validation import align_exposures, index_diagnostic
    dates=pd.to_datetime(['2016-01-03','2016-01-04','2016-01-05'])
    curve=pd.DataFrame(dict(trade_date=dates,equity=[1e6]*3,market_value=[0.,0.,0.]))
    exposures=pd.DataFrame(dict(trade_date=dates[1:],exposure=[1.,0.]))
    prices=pd.Series([100.,90.,99.],index=pd.to_datetime(['2015-12-31','2016-01-04','2016-01-05']))
    aligned=align_exposures(curve,exposures)
    assert aligned.exposure.tolist()==[0.,1.,0.]
    result=index_diagnostic(curve,exposures,prices)
    np.testing.assert_allclose(result.equity,[1e6,1e6,1.1e6])
    with pytest.raises(ValueError,match='calendar'):
        align_exposures(curve,exposures.iloc[:1])


def test_price_benchmark_seed_uses_last_known_prior_close():
    from core.quant.research.final_validation import benchmark_levels
    dates=pd.to_datetime(['2016-01-03','2016-01-04','2016-01-05'])
    prices=pd.Series([100.,90.,99.],index=pd.to_datetime(['2015-12-31','2016-01-04','2016-01-05']))
    np.testing.assert_allclose(benchmark_levels(dates,prices),[100.,90.,99.])
    with pytest.raises(ValueError,match='benchmark'):
        benchmark_levels(dates,prices.iloc[:2])


def test_winner_dependence_distinguishes_net_and_positive_profit():
    from core.quant.research.final_validation import winner_dependence
    trades = pd.DataFrame({'net_pnl': [100., 50., -100.]})
    row = winner_dependence(trades)
    assert row['net_pnl'] == 50.
    assert row['top1_share_net'] == 2.
    assert row['top1_share_positive'] == pytest.approx(2/3)
    assert row['net_pnl_without_top1_fixed_path'] == -50.
    assert row['fixed_path_not_replayed_account'] is True


def test_freeze_and_daily_journal_reject_overwrite_late_signals_and_tampering(tmp_path):
    from core.quant.research.final_validation import DailyJournal
    journal = DailyJournal(tmp_path)
    journal.freeze({'versions': ['D23', 'MA5_20']}, now='2026-10-19T08:00:00+08:00')
    with pytest.raises(FileExistsError):
        journal.freeze({}, now='2026-10-19T08:00:01+08:00')
    payload = dict(signal_date='2026-10-19', next_open='2026-10-20T09:30:00+08:00',
                   input_hashes={'bars': 'abc'}, signals=[], orders=[], fills=[],
                   positions=[], nav=1e6, cash=1e6, status='complete')
    result = journal.append('D23', payload, now='2026-10-19T17:00:00+08:00')
    assert result['prospective'] is True
    assert journal.verify()['records'] == 1
    with pytest.raises(FileExistsError):
        journal.append('D23', payload, now='2026-10-19T17:01:00+08:00')
    with pytest.raises(ValueError, match='deadline'):
        journal.append('MA5_20', payload, now='2026-10-20T10:00:00+08:00')
    late = journal.append('MA5_20', payload, now='2026-10-20T10:00:00+08:00', backfill=True)
    assert late['prospective'] is False
    assert journal.verify()['records'] == 2
    record = next((tmp_path/'records').glob('*.json'))
    record.write_text('{}', encoding='utf-8')
    with pytest.raises(ValueError, match='hash'):
        journal.verify()


def test_journal_rejects_incomplete_or_pre_freeze_or_missing_fields(tmp_path):
    from core.quant.research.final_validation import DailyJournal
    journal = DailyJournal(tmp_path)
    journal.freeze({'versions': ['D23', 'MA5_20']}, now='2026-10-19T08:00:00+08:00')
    payload = dict(signal_date='2026-10-18', next_open='2026-10-19T09:30:00+08:00',
                   input_hashes={'bars': 'abc'}, signals=[], orders=[], fills=[], positions=[],
                   nav=1e6, cash=1e6, status='complete')
    with pytest.raises(ValueError, match='freeze'):
        journal.append('D23', payload, now='2026-10-19T08:01:00+08:00')
    payload['signal_date'] = '2026-10-19'
    payload['next_open'] = '2026-10-20T09:30:00+08:00'
    payload['status'] = 'missing_data'
    with pytest.raises(ValueError, match='incomplete'):
        journal.append('D23', payload, now='2026-10-19T17:00:00+08:00')
    payload['status'] = 'complete'
    payload['cash'] = -1.
    with pytest.raises(ValueError, match='cash'):
        journal.append('D23', payload, now='2026-10-19T17:00:00+08:00')


def test_skipped_winner_filter_removes_only_originating_entry():
    from core.quant.research.final_validation import SkipEntry
    from core.quant.contracts import OrderRequest, OrderSide
    day = date(2021, 1, 5)
    buy = OrderRequest('one', '600000.SH', OrderSide.BUY, day, None, 100, reason='entry')
    sell = OrderRequest('two', '600000.SH', OrderSide.SELL, day, None, 100, reason='exit')
    provider = SkipEntry(lambda *args: [buy, sell], '600000.SH', day)
    assert provider(day, None, None) == [sell]
    assert provider(date(2021, 1, 6), None, None) == [buy, sell]


def test_audit_window_metrics_include_previous_close_without_future_rows():
    from core.quant.research.final_validation import summarize_curve
    curve = pd.DataFrame({'trade_date': ['2020-12-31','2021-01-04','2021-01-05','2022-01-04'],
                          'equity': [100., 110., 121., 1.]})
    row = summarize_curve(curve, 2021, 2021)
    assert row['total_return'] == pytest.approx(.21)
    assert row['return_days'] == 2
