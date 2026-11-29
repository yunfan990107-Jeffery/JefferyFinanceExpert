import numpy as np
import pandas as pd


def confirmation_frame():
    days = pd.date_range('2021-01-04', periods=8, freq='B')
    frame = pd.DataFrame(dict(trade_date=days, continuous_close=[10.,10.1,10.6,10.7,10.8,10.9,11.,11.1],
        continuous_high=[10.2,10.3,10.8,10.9,11.,11.1,11.2,11.3],
        continuous_low=[9.8,9.9,10.1,10.2,10.3,10.4,10.5,10.6],
        volume_shares=[100.,100.,180.,180.,180.,180.,180.,180.],
        prior_volume5=[120.]*8, ma5=[9.9]*8, white_line=[10.]*8,
        yellow_line=[9.5]*8, j_value=[10.,20.,40.,40.,40.,40.,40.,40.],
        daily_return=[.01,.01,.049,.01,.01,.01,.01,.01],
        continuous_open=[9.9,10.,10.1,10.2,10.3,10.4,10.5,10.6],
        is_entry_eligible=[True]*8))
    return frame, days


def test_confirmation_is_later_and_fires_only_once_per_setup():
    from core.strategy_three.signals import confirmation_signals
    frame, days = confirmation_frame()
    setup = pd.Series([True,False,False,False,False,False,False,False])
    result = confirmation_signals(frame, setup, days)
    assert result.hit.tolist() == [False,False,True,False,False,False,False,False]
    assert result.loc[2, 'setup_date'] == days[0].date()


def test_breaking_setup_low_invalidates_later_recovery():
    from core.strategy_three.signals import confirmation_signals
    frame, days = confirmation_frame()
    frame.loc[1, 'continuous_low'] = 9.7
    result = confirmation_signals(frame,pd.Series([True]+[False]*7),days)
    assert not result.hit.any()


def test_expiry_counts_market_days_including_suspended_stock_days():
    from core.strategy_three.signals import confirmation_signals
    frame, days = confirmation_frame()
    sparse = frame.iloc[[0,6,7]].reset_index(drop=True)
    sparse.loc[1, 'daily_return'] = .04
    result = confirmation_signals(sparse,pd.Series([True,False,False]),days)
    assert not result.hit.any()


def test_appending_future_rows_cannot_change_past_confirmation():
    from core.strategy_three.signals import confirmation_signals
    frame, days = confirmation_frame()
    setup = pd.Series([True]+[False]*7)
    a = confirmation_signals(frame.iloc[:4],setup.iloc[:4],days[:4])
    b = confirmation_signals(frame,setup,days).iloc[:4]
    pd.testing.assert_frame_equal(a,b)


def test_ineligible_confirmation_day_never_fires():
    from core.strategy_three.signals import confirmation_signals
    frame, days = confirmation_frame()
    frame['is_entry_eligible'] = False
    result = confirmation_signals(frame,pd.Series([True]+[False]*7),days)
    assert not result.hit.any()


def wave_frame():
    close = np.array([10.,10.1,10.3,10.2,10.5,10.8,11.2,11.6,11.8,12.,11.8,11.6,11.3])
    return pd.DataFrame(dict(ts_code=['600000.SH']*len(close),
        trade_date=pd.date_range('2021-01-04',periods=len(close),freq='B'),
        continuous_close=close, continuous_high=close+.1, continuous_low=close-.1,
        volume_shares=[200.]*10+[100.,80.,60.], s1_signal=[False]*len(close)))


def test_wave_requires_prior_rise_and_contracting_pullback():
    from core.strategy_three.signals import wave_structure
    frame = wave_frame()
    result = wave_structure(frame,[12])
    assert bool(result.loc[12,'wave_hit'])
    assert result.loc[12,'pullback_days'] == 3
    assert result.loc[12,'pullback_volume_ratio'] < .7
    frame.loc[10:12,'volume_shares'] = 500.
    assert not bool(wave_structure(frame,[12]).loc[12,'wave_hit'])


def test_wave_rejects_broken_origin_and_distribution_during_pullback():
    from core.strategy_three.signals import wave_structure
    frame = wave_frame()
    frame.loc[11,'s1_signal'] = True
    assert not bool(wave_structure(frame,[12]).loc[12,'wave_hit'])
    frame.loc[11,'s1_signal'] = False
    frame.loc[11,'continuous_low'] = 9.
    assert not bool(wave_structure(frame,[12]).loc[12,'wave_hit'])


def test_wave_features_are_truncation_invariant():
    from core.strategy_three.signals import wave_structure
    frame = wave_frame()
    future = frame.iloc[-1:].copy()
    future['trade_date'] = future.trade_date+pd.Timedelta(days=3)
    future['continuous_high'] = 100.
    a = wave_structure(frame,[12])
    b = wave_structure(pd.concat([frame,future],ignore_index=True),[12]).iloc[:13]
    pd.testing.assert_frame_equal(a,b)


def test_build_features_keeps_legacy_factor_and_future_invariance():
    from core.strategy_three.signals import build_features
    from tests.quant.factors.conftest import random_walk_bars
    from core.quant.factors import compute_factor_by_ref
    bars = random_walk_bars(42,200)
    calendar = pd.to_datetime(bars.trade_date)
    result = build_features(bars,calendar)
    expected = compute_factor_by_ref('zg.b1.v2',bars).entry_hit.fillna(False).astype(bool)
    np.testing.assert_array_equal(result.legacy_v2, expected & (np.arange(200)>=113)
                                   & bars.is_entry_eligible.fillna(False).to_numpy(bool))
    short = build_features(bars.iloc[:160],calendar[:160])
    pd.testing.assert_frame_equal(short,result.iloc[:160].reset_index(drop=True))


def test_b2_confirmation_checks_j_volume_shadow_and_three_session_window():
    from core.strategy_three.signals import confirmation_signals
    frame, days = confirmation_frame()
    frame.loc[2,'volume_shares'] = 200.
    setup = pd.Series([True]+[False]*7)
    assert bool(confirmation_signals(frame,setup,days,mode='b2').hit.iloc[2])
    frame.loc[2,'j_value'] = 55.
    assert not confirmation_signals(frame,setup,days,mode='b2').hit.any()
    frame.loc[2,'j_value'] = 40.
    frame.loc[2,'volume_shares'] = 180.  # exact 1.5x fails strict greater-than
    assert not confirmation_signals(frame,setup,days,mode='b2').hit.any()


def test_repeated_setups_do_not_extend_the_original_confirmation_deadline():
    from core.strategy_three.signals import confirmation_signals
    frame, days = confirmation_frame()
    frame.loc[:5,'volume_shares'] = 100.
    frame.loc[6,'volume_shares'] = 200.
    setup = pd.Series([True]*6+[False]*2)
    result = confirmation_signals(frame,setup,days)
    assert not result.hit.any()
