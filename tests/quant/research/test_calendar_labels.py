from datetime import date

import numpy as np
import pandas as pd
import pytest

from core.quant.engine.costs import CostModel
from core.quant.research.calendar_labels import build_calendar_labels, purged_periods


def panel(n=8):
    dates = pd.bdate_range("2023-08-23", periods=n)
    frame = pd.DataFrame({"trade_date": dates, "ts_code": "600000.SH"})
    for name in ("open", "high", "low", "close", "continuous_open", "continuous_close"):
        frame[name] = 10.0
    frame["volume_shares"] = 1_000_000.0
    frame["up_limit"] = 11.0
    frame["down_limit"] = 9.0
    frame["is_tradable"] = True
    frame["is_entry_eligible"] = True
    frame["hit"] = False
    frame.loc[0, "hit"] = True
    return frame, dates


FREE = CostModel(commission_rate=0, min_commission=0, stamp_duty_rate=0,
                 transfer_fee_rate=0, slippage_rate=0)


def labels(frame, dates, **kwargs):
    return build_calendar_labels(frame, dates, signal_column="hit", costs=FREE,
                                 historical_fees=False, **kwargs)


def test_st_after_entry_stays_in_path_and_exit_is_sellable():
    frame, dates = panel()
    frame.loc[2:, "is_entry_eligible"] = False
    result = labels(frame, dates, horizon=3).iloc[0]
    assert result.status == "closed"
    assert result.target_date == dates[3]
    assert result.exit_date == dates[3]


def test_missing_session_does_not_compress_horizon():
    frame, dates = panel()
    frame = frame.drop(index=2)
    result = labels(frame, dates, horizon=3).iloc[0]
    assert result.target_date == dates[3]


def test_entry_is_cancelled_instead_of_waiting_for_reopening():
    frame, dates = panel()
    frame.loc[1, "is_tradable"] = False
    assert labels(frame, dates, horizon=3).iloc[0].status == "entry_unavailable"


def test_limit_entry_and_limit_exit_are_separate():
    frame, dates = panel()
    frame.loc[1, "open"] = 11.0
    assert labels(frame, dates, horizon=3).iloc[0].status == "entry_limit_up"
    frame.loc[1, "open"] = 10.0
    frame.loc[3, "close"] = 9.0
    result = labels(frame, dates, horizon=3).iloc[0]
    assert result.exit_date == dates[4]
    assert result.exit_delay_sessions == 1


def test_h1_is_diagnostic_not_executable_t_plus_one_roundtrip():
    frame, dates = panel()
    result = labels(frame, dates, horizon=1).iloc[0]
    assert result.status == "t_plus_one_diagnostic"
    assert not result.executable


def test_tail_and_delisting_are_not_silently_dropped():
    frame, dates = panel()
    assert labels(frame, dates, horizon=9).iloc[0].status == "tail_censored"
    shortened = frame.iloc[:3]
    result = labels(shortened, dates, horizon=3, delist_date=dates[3]).iloc[0]
    assert result.status == "delisted_unresolved"
    assert np.isnan(result.net_return_pct)
    assert result.loss_bound_pct == -100.0


def test_adjusted_return_and_slippage_are_applied():
    frame, dates = panel()
    frame.loc[3, "close"] = 5.5
    frame.loc[3, "down_limit"] = 4.0
    frame.loc[3, "continuous_close"] = 11.0
    result = labels(frame, dates, horizon=3).iloc[0]
    assert result.gross_return_pct == pytest.approx(10)
    assert result.net_return_pct == pytest.approx(10)
    assert result.adjustment_changed
    paid = build_calendar_labels(frame, dates, signal_column="hit", horizon=3,
                                 costs=CostModel(slippage_rate=.001), historical_fees=False).iloc[0]
    assert paid.net_return_pct < result.net_return_pct


def test_historical_fee_change_and_label_boundary():
    frame, dates = panel()
    before = build_calendar_labels(frame, dates, signal_column="hit", horizon=2).iloc[0]
    after = build_calendar_labels(frame, dates, signal_column="hit", horizon=3).iloc[0]
    assert after.net_return_pct > before.net_return_pct
    sample = pd.DataFrame({"signal_date": pd.to_datetime(["2020-12-10", "2020-12-30", "2021-01-05"]),
                           "exit_date": pd.to_datetime(["2020-12-30", "2021-01-28", "2021-02-02"])})
    assert purged_periods(sample).tolist() == ["discovery", "boundary_purged", "validation"]


def test_completed_labels_do_not_change_when_future_is_appended():
    frame, dates = panel(40)
    frame['close'] = np.linspace(10, 10.8, 40)
    frame['continuous_close'] = frame.close
    prefix = labels(frame.iloc[:25], dates[:25], horizon=20).iloc[0]
    extended = labels(frame, dates, horizon=20).iloc[0]
    for column in ('entry_date', 'target_date', 'exit_date', 'gross_return_pct', 'net_return_pct', 'status'):
        assert prefix[column] == extended[column]


def test_capacity_rejection_and_delayed_exit_are_recorded():
    frame, dates = panel()
    frame.loc[1, 'volume_shares'] = 100
    assert labels(frame, dates, horizon=3).iloc[0].status == 'entry_capacity'
    frame.loc[1, 'volume_shares'] = 1_000_000
    frame.loc[3:4, 'volume_shares'] = 100
    result = labels(frame, dates, horizon=3).iloc[0]
    assert result.exit_date == dates[5]
    assert result.exit_delay_sessions == 2
