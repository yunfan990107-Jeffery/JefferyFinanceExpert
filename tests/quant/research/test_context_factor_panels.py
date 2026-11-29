import numpy as np
import pandas as pd

from core.quant.research.context_factor_panels import (
    attach_stratum_controls,
    build_double5_panel,
    build_industry_day_panel,
    build_market_day_panel,
)


def _events():
    dates = pd.to_datetime(["2020-01-02"] * 4 + ["2020-01-03"] * 2)
    return pd.DataFrame({
        "signal_date": dates,
        "ts_code": ["a", "b", "c", "d", "a", "b"],
        "industry": ["I1", "I1", "I2", "", "I1", "I2"],
        "status": ["closed", "closed", "entry_limit_up", "closed", "unresolved_exit", "closed"],
        "entered": [True, True, False, True, True, True],
        "net_return_pct": [1.0, 3.0, np.nan, 99.0, np.nan, 10.0],
        "adjustment_changed": [False, False, False, False, False, True],
        "B": [True, False, False, False, True, False],
        "period": "discovery",
    })


def test_market_panel_gives_each_date_one_observation():
    events = pd.DataFrame({
        "signal_date": pd.to_datetime(["2020-01-02"] * 2 + ["2020-01-03"] * 20),
        "status": "closed", "net_return_pct": [1, 3] + [10] * 20,
        "entered": True, "adjustment_changed": False, "period": "discovery",
    })
    result = build_market_day_panel(events)
    assert result.mean_net.tolist() == [2, 10]
    assert len(result) == 2


def test_pressure_outcome_keeps_rejections_and_unresolved_positions():
    result = build_market_day_panel(_events())
    first, second = result.iloc[0], result.iloc[1]
    assert (first.attempts, first.entered, first.closed) == (4, 3, 3)
    assert first.stress_mean == (1 + 3 + 0 + 99) / 4
    assert second.mean_net == 10
    assert second.stress_mean == (-100 + 10) / 2


def test_industry_panel_aggregates_members_and_audits_missing_industry():
    result, audit = build_industry_day_panel(_events())
    assert result[["signal_date", "industry"]].duplicated().sum() == 0
    assert result.loc[(result.signal_date.eq("2020-01-02")) & result.industry.eq("I1"), "mean_net"].iloc[0] == 2
    assert audit == {"events": 6, "with_industry": 5, "missing_industry": 1}
    assert not result.industry.eq("").any()


def test_double5_panel_keeps_only_registered_nonoverlapping_signals():
    result = build_double5_panel(_events())
    assert result.ts_code.tolist() == ["a", "a"]
    assert result.complete.tolist()[0] == 1
    assert np.isnan(result.complete.tolist()[1])
    assert result.stress.tolist() == [1, -100]


def test_stratum_controls_use_same_date_industry_volatility_and_liquidity():
    frame = pd.DataFrame({
        "signal_date": pd.to_datetime(["2020-01-02"] * 5),
        "ts_code": ["signal", "c1", "c2", "other-industry", "raw-signal"],
        "industry": ["I1", "I1", "I1", "I2", "I1"],
        "volatility": [1.0] * 5, "liquidity": [1.0] * 5,
        "status": "closed", "entered": True,
        "net_return_pct": [5.0, 1.0, 3.0, 100.0, -100.0],
        "adjustment_changed": False,
        "B": [True, False, False, False, False],
        "raw_hit": [True, False, False, False, True],
        "period": "discovery",
    })
    result = attach_stratum_controls(frame)
    assert result.ts_code.tolist() == ["signal"]
    assert result.matched_control_count.iloc[0] == 2
    assert result.matched_complete_delta.iloc[0] == 3
    assert result.matched_stress_delta.iloc[0] == 3


def test_stratum_controls_keep_unmatched_signals_visible():
    frame = _events().assign(raw_hit=True, volatility=1.0, liquidity=1.0)
    result = attach_stratum_controls(frame)
    assert len(result) == 2
    assert result.matched_control_count.eq(0).all()
    assert result.matched_complete_delta.isna().all()
