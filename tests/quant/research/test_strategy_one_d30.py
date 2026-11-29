import duckdb
import numpy as np
import pandas as pd

from core.quant.research.strategy_one_d30 import (
    correlation_snapshot, load_pressure_features, drawdown_episodes,
)


def test_correlation_uses_only_signal_date_history_and_excludes_self():
    dates = pd.bdate_range('2020-01-01', periods=100)
    rng = np.random.default_rng(7)
    values = rng.normal(size=100)
    returns = pd.DataFrame({'a': values, 'b': values, 'c': -values}, index=dates)
    result = correlation_snapshot(returns, dates[65], ['a', 'b', 'c'])
    changed = returns.copy()
    changed.loc[dates[66]:, 'b'] *= -100
    pd.testing.assert_frame_equal(result, correlation_snapshot(changed, dates[65], ['a', 'b', 'c']))
    assert result.loc['a', 'max_corr'] == 1.0
    assert result.loc['c', 'max_corr'] == -1.0
    assert result.loc['a', 'peer_count'] == 2
    assert correlation_snapshot(returns, dates[65], ['a']).loc['a', 'peer_count'] == 0


def test_missing_prices_cannot_create_correlation_observations():
    dates = pd.bdate_range('2020-01-01', periods=60)
    returns = pd.DataFrame({'a': np.arange(60.), 'b': np.arange(60.)}, index=dates)
    returns.loc[dates[:25], 'b'] = np.nan
    result = correlation_snapshot(returns, dates[-1], ['a', 'b'])
    assert result.loc['a', 'peer_count'] == 0
    assert pd.isna(result.loc['a', 'max_corr'])


def test_pressure_excludes_signal_candle_and_future_data():
    dates = pd.bdate_range('2020-01-01', periods=45)
    raw = pd.DataFrame({'ts_code': 'a', 'trade_date': dates,
                        'close': 100 - np.arange(45.), 'vol': 100.0,
                        'amount': 1000.0})
    keys = pd.DataFrame({'ts_code': ['a'], 'signal_date': [dates[35]]})
    conn = duckdb.connect()
    conn.register('raw_daily', raw)
    conn.register('raw_adj_factor', raw[['ts_code','trade_date']].assign(adj_factor=1.0))
    conn.register('raw_daily_basic', raw[['ts_code','trade_date']].assign(total_mv=1000.0))
    first = load_pressure_features(conn, keys)
    raw.loc[35:, ['close', 'vol']] = [10000., 1000000.]
    conn.register('raw_daily', raw)
    second = load_pressure_features(conn, keys)
    assert first.pressure_ratio.iloc[0] == 1.0
    assert first.recent_down_days.iloc[0] == 10
    assert first.prior_return10.iloc[0] < 0
    pd.testing.assert_series_equal(first.pressure_ratio, second.pressure_ratio)
    pd.testing.assert_series_equal(first.prior_return10, second.prior_return10)
    conn.close()


def test_drawdown_episodes_separate_recovered_and_open_drawdowns():
    equity = pd.DataFrame({'trade_date': pd.bdate_range('2020-01-01', periods=7),
                           'equity': [100, 120, 90, 120, 130, 100, 110]})
    result = drawdown_episodes(equity)
    assert len(result) == 2
    assert np.isclose(result.iloc[0].max_drawdown, .25)
    assert result.iloc[0].recovery_date == equity.trade_date.iloc[3]
    assert pd.isna(result.iloc[1].recovery_date)
