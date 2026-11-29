import pytest

from core.daily_picks.performance import calculate_performance


def pick():
    return dict(id='p1', ts_code='600000.SH', reference_date='2026-11-09', reference_close=10,
                reference_adj_factor=1, published_at='2026-11-09T20:30:00+08:00')


def test_adjusted_dual_curves_and_drawdown_include_baselines():
    bars = [dict(day='2026-11-09', open=10, close=10, adj_factor=1),
            dict(day='2026-11-10', open=5.5, close=6, adj_factor=2),
            dict(day='2026-11-11', open=6, close=5, adj_factor=2)]
    result = calculate_performance(pick(), bars, ['2026-11-09','2026-11-10','2026-11-11'])
    assert result['curve'][1]['reference_return'] == pytest.approx(.2)
    assert result['curve'][1]['next_open_return'] == pytest.approx(6/5.5-1)
    assert result['reference']['max_drawdown'] == pytest.approx(1-10/12)
    assert result['next_open']['baseline_price'] == 5.5
    assert result['next_open']['latest_return'] == pytest.approx(5/5.5-1)


def test_suspension_does_not_shift_next_open_or_horizon():
    bars = [dict(day='2026-11-09', open=10, close=10, adj_factor=1),
            dict(day='2026-11-11', open=11, close=11, adj_factor=1)]
    result = calculate_performance(pick(), bars, ['2026-11-09','2026-11-10','2026-11-11'])
    assert result['next_open']['baseline_date'] == '2026-11-10'
    assert result['next_open']['latest_return'] is None
    assert result['curve'][1]['reference_return'] is None


def test_missing_adjustment_and_future_bars_do_not_produce_fake_returns():
    bars = [dict(day='2026-11-09', open=10, close=10, adj_factor=1),
            dict(day='2026-11-10', open=10, close=11, adj_factor=None),
            dict(day='2099-01-01', open=10, close=100, adj_factor=1)]
    result = calculate_performance(pick(), bars, ['2026-11-09','2026-11-10'], through='2026-11-10')
    assert result['curve'][-1]['reference_return'] is None
    assert result['reference']['latest_return'] is None
    assert result['next_open']['baseline_price'] is None
    assert result['warnings']
    assert all(row['day'] <= '2026-11-10' for row in result['curve'])


def test_conflicting_reference_price_is_not_silently_used():
    bars = [dict(day='2026-11-09', open=8, close=8, adj_factor=1),
            dict(day='2026-11-10', open=8, close=9, adj_factor=1)]
    result = calculate_performance(pick(),bars,['2026-11-09','2026-11-10'])
    assert result['reference']['latest_return'] is None
    assert any('不一致' in message for message in result['warnings'])


def test_horizon_is_fifth_exchange_session_after_publication_not_fifth_quote():
    sessions = ['2026-11-09','2026-11-10','2026-11-11','2026-11-12','2026-11-13','2026-11-16']
    bars = [dict(day=d, open=10, close=10+i, adj_factor=1) for i,d in enumerate(sessions)]
    result = calculate_performance(pick(), bars, sessions, through='2026-11-16')
    assert result['reference']['horizons']['5'] == pytest.approx(.5)
    assert result['reference']['horizons']['10'] is None
    assert result['reference']['horizon_status']['10']=='not_due'
