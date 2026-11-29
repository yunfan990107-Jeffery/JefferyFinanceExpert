import numpy as np
import pandas as pd
import pytest


def test_market_lag_uses_five_calendar_sessions_not_five_available_rows():
    from core.strategy_two.context_study import market_context
    dates = pd.date_range('2021-01-04', periods=7, freq='B')
    daily = pd.DataFrame(dict(trade_date=dates.delete(2), breadth=[.2,.3,.4,.5,.6,.7],
                              vol_median=[.02]*6))
    result = market_context(daily, dates).set_index('trade_date')
    assert result.loc[dates[5], 'breadth_change5'] == pytest.approx(.4)
    assert np.isnan(result.loc[dates[2], 'breadth'])
    assert np.isnan(result.loc[dates[4], 'breadth_change5'])


def test_appending_future_market_rows_never_changes_past_context():
    from core.strategy_two.context_study import market_context
    dates = pd.date_range('2021-01-04', periods=12, freq='B')
    daily = pd.DataFrame(dict(trade_date=dates, breadth=np.arange(12)/12, vol_median=[.02]*12))
    short = market_context(daily.iloc[:8], dates[:8])
    long = market_context(daily, dates).iloc[:8]
    pd.testing.assert_frame_equal(short, long)


def test_four_stock_structures_are_exhaustive_without_unknowns():
    from core.strategy_two.context_study import classify_context
    frame = pd.DataFrame(dict(close_above_yellow=[True,True,False,False],
        trend20=[-.01,.01,.01,-.01], breadth_change5=[.01]*4,
        vol20=[.01,.03,.02,.01], vol_median=[.02]*4))
    result = classify_context(frame)
    assert result.stock_structure.tolist() == ['above_yellow_pullback','above_yellow_extension',
                                               'below_yellow_rebound','below_yellow_weak']
    assert result.vol_group.tolist() == ['low','high','low','low']
    assert result.scene.str.startswith('improving__').all()


def test_unknown_context_is_not_silently_classified_as_weak():
    from core.strategy_two.context_study import classify_context
    frame = pd.DataFrame(dict(close_above_yellow=[None,True,False],trend20=[-.01,np.nan,-.01],
        breadth_change5=[0.,0.,np.nan],vol20=[.01]*3,vol_median=[.02]*3))
    assert classify_context(frame).scene.tolist() == ['unknown']*3


def test_market_dates_must_be_unique_and_chronological_calendar():
    from core.strategy_two.context_study import market_context
    dates = pd.date_range('2021-01-04', periods=6, freq='B')
    daily = pd.DataFrame(dict(trade_date=dates,breadth=[.3]*6,vol_median=[.02]*6))
    with pytest.raises(ValueError, match='duplicate'):
        market_context(pd.concat([daily,daily.iloc[:1]]),dates)
    with pytest.raises(ValueError, match='calendar'):
        market_context(daily,dates[::-1])


def test_evaluation_gates_are_serializable_native_booleans():
    import json
    from core.strategy_two.context_study import SCENES, evaluate
    dates = pd.date_range('2021-01-04', periods=2, freq='B')
    rows = []
    for scene in SCENES:
        for day in dates:
            rows.append(dict(policy='naked_h5', scene=scene, signal_date=day.date(),
                target_status='closed', entry_quantity=100, target_point_10=.02,
                target_point_20=.018, control_point_10=.01, increment_10=.01,
                increment_20=.009, clean_pair=True, matched=True, target_open=False,
                breadth=.5, vol20=.02, vol_group='low'))
    summary, *_ = evaluate(pd.DataFrame(rows), [d.date() for d in dates])
    primary = summary.loc[summary.policy.eq('naked_h5') & summary.scene.ne('unknown')]
    assert len(primary) == 8
    assert all(type(value) is bool for checks in primary.gate_checks
               for value in json.loads(checks).values())
