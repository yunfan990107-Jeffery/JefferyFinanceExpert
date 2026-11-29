import duckdb
import numpy as np
import pandas as pd

from core.quant.research.signal_quality_catalog import FEATURES
from core.quant.research.signal_quality_features import load_signal_features


def _connection():
    connection = duckdb.connect()
    dates = pd.bdate_range("2020-01-01", periods=80)
    number = np.arange(1, 81, dtype=float)
    daily = pd.DataFrame({
        "ts_code": "000001.SZ", "trade_date": dates,
        "open": 10 + number / 10, "high": 10.5 + number / 10,
        "low": 9.5 + number / 10, "close": 10.2 + number / 10,
        "pre_close": 10.1 + number / 10, "pct_chg": number / 100,
        "vol": number * 100, "amount": number * 1000,
    })
    adjustment = pd.DataFrame({
        "ts_code": "000001.SZ", "trade_date": dates, "adj_factor": 2.0,
    })
    basic = pd.DataFrame({
        "ts_code": "000001.SZ", "trade_date": dates,
        "turnover_rate_f": number / 10, "volume_ratio": 1.0,
        "limit_status": 0,
    })
    signal = pd.DataFrame({"ts_code": ["000001.SZ"], "signal_date": [dates[60]]})
    for name, frame in (("raw_daily", daily), ("raw_adj_factor", adjustment),
                        ("raw_daily_basic", basic), ("signals", signal)):
        connection.register(f"_{name}", frame)
        connection.execute(f"create table {name} as select * from _{name}")
    return connection, dates


def test_signal_features_do_not_change_when_future_rows_change():
    connection, dates = _connection()
    before = load_signal_features(connection, "signals")
    connection.execute(
        "update raw_daily set close=close*9, high=high*9, vol=vol*9 "
        "where trade_date>?", [dates[60]],
    )
    after = load_signal_features(connection, "signals")
    pd.testing.assert_frame_equal(before, after)


def test_prior_windows_exclude_signal_day_and_feature_contract_is_complete():
    connection, _ = _connection()
    result = load_signal_features(connection, "signals")
    expected = {"ts_code", "signal_date", *(feature.feature_id for feature in FEATURES)}
    assert set(result.columns) == expected
    row = result.iloc[0]
    assert row.volume_vs_prior5 == 6100 / np.mean([5600, 5700, 5800, 5900, 6000])
    assert row.limit_up_10 == 0
    assert np.isfinite(row.return60)


def test_current_limit_up_is_not_counted_in_prior_ten_days():
    connection, dates = _connection()
    connection.execute(
        "update raw_daily_basic set limit_status=1 where trade_date=?", [dates[60]]
    )
    assert load_signal_features(connection, "signals").iloc[0].limit_up_10 == 0
