"""D54 fixed-universe sector comparison boundaries."""
import importlib
import numpy as np
import pandas as pd


def module():
    name = 'core.quant.research.double5_sector'
    assert importlib.util.find_spec(name) is not None, 'D54 module not implemented'
    return importlib.import_module(name)


def conditions(n=6):
    return pd.DataFrame(dict(ready=[True]*n, up=[True,True,True,False,False,False][:n],
        down=[False,False,False,True,False,False][:n],
        up_age=[1,21,2,0,0,0][:n], return20=[.02,.04,.11,0,0,0][:n],
        return60=[.04,.10,.10,0,0,0][:n]))


def bars(n=30):
    dates=pd.bdate_range('2020-01-01',periods=n)
    return pd.DataFrame(dict(trade_date=dates, open=np.arange(n)+100., close=np.arange(n)+100.5,
        adj_factor=np.ones(n), up_limit=np.full(n,1000.),down_limit=np.full(n,1.),
        is_suspended=False,is_entry_eligible=True))


def test_state_groups_are_exclusive_and_hot_precedes_early():
    m=module();f=conditions();f.loc[5,'ready']=False
    assert m.classify_states(f).tolist()==['early_up','established_up','extended_up','weak','range','unknown']


def test_hot_boundaries_are_strict():
    m=module();f=conditions(1);f.loc[0,['return20','return60']]=[.10,.20]
    assert m.classify_states(f).iloc[0]=='early_up'
    f.loc[0,'return60']=.2000001
    assert m.classify_states(f).iloc[0]=='extended_up'


def test_cooldown_is_shared_across_groups_and_independent_of_future_label():
    m=module();d=pd.bdate_range('2020-01-01',periods=50)
    f=pd.DataFrame(dict(ts_code=['A']*4,trade_date=d[[0,1,20,21]],group=['unknown','early_up','weak','range']))
    out=m.nonoverlap_events(f,d)
    assert out.trade_date.tolist()==[d[0],d[21]]


def test_cooldown_resets_per_stock():
    m=module();d=pd.bdate_range('2020-01-01',periods=50)
    f=pd.DataFrame(dict(ts_code=['A','B','A','B'],trade_date=d[[0,0,21,21]]))
    assert len(m.nonoverlap_events(f,d))==4


def test_event_window_next_open_to_twenty_sessions_later():
    m=module();b=bars();labels=m.price_labels(b,pd.DatetimeIndex(b.trade_date),slippage=0)
    x=labels.iloc[0]
    assert x.entry_date==b.trade_date.iloc[1] and x.exit_date==b.trade_date.iloc[21]
    assert np.isclose(x.gross_return,121/101-1)
    expected=(121/101)*(1-.00025-.0005-.00001)/(1+.00025+.00001)-1
    assert np.isclose(x.net_return,expected)


def test_prices_are_adjusted_but_obstacles_do_not_discard_outcomes():
    m=module();b=bars();b.loc[10:,'adj_factor']=2.;b.loc[10:,['open','close']]/=2
    b.loc[1,'up_limit']=b.open.iloc[1]
    label=m.price_labels(b,pd.DatetimeIndex(b.trade_date),slippage=0).iloc[0]
    assert np.isclose(label.gross_return,121/101-1)
    assert label.entry_obstacle and np.isfinite(label.net_return)


def test_missing_middle_day_and_unmatured_tail_remain_missing():
    m=module();b=bars();calendar=pd.DatetimeIndex(b.trade_date)
    labels=m.price_labels(b.drop(index=10),calendar)
    assert np.isnan(labels.net_return.iloc[0])
    labels=m.price_labels(b,calendar)
    assert labels.net_return.iloc[-21:].isna().all()


def test_future_prices_cannot_change_sector_states_before_cutoff():
    m=module();d=pd.bdate_range('2020-01-01',periods=130)
    daily=pd.DataFrame(dict(index_code='S',trade_date=d,daily_return=np.full(130,.001)))
    cycles=pd.DataFrame(dict(index_code='S',trade_date=d,w_ready=True,weekly_trend=True,w_available=d))
    a=m.sector_states(daily,cycles);daily.loc[daily.index>=100,'daily_return']=.20
    b=m.sector_states(daily,cycles)
    pd.testing.assert_frame_equal(a.iloc[:100],b.iloc[:100])


def test_cycle_available_after_today_is_rejected():
    m=module();d=pd.bdate_range('2020-01-01',periods=80)
    daily=pd.DataFrame(dict(index_code='S',trade_date=d,daily_return=.001))
    cycles=pd.DataFrame(dict(index_code='S',trade_date=d,w_ready=True,weekly_trend=True,w_available=d+pd.Timedelta(days=1)))
    import pytest
    with pytest.raises(ValueError,match='future'):
        m.sector_states(daily,cycles)


def test_same_day_controls_equal_weight_industries_not_stock_counts():
    m=module();day=pd.Timestamp('2020-01-01');rows=[]
    for group,industry,value,count in [('early_up','A',1.,10),('early_up','B',0.,1),('range','C',0.,1),('range','D',0.,1)]:
        rows.extend(dict(trade_date=day,index_code=industry,group=group,net_return=value,close_excess=value) for _ in range(count))
    out=m.daily_contrasts(pd.DataFrame(rows),minimum_industries=2)
    row=out.loc[out.contrast.eq('early_vs_range')].iloc[0]
    assert row['mean']==.5 and row['win']==.5 and row['excess']==.5


def test_missing_or_sparse_control_is_not_zero():
    m=module();day=pd.Timestamp('2020-01-01')
    f=pd.DataFrame([dict(trade_date=day,index_code='A',group='early_up',net_return=.1,close_excess=.05),
                    dict(trade_date=day,index_code='B',group='range',net_return=.01,close_excess=.01)])
    out=m.daily_contrasts(f)
    assert out.loc[out.contrast.eq('early_vs_range'),['mean','win','excess']].isna().all().all()


def test_raw_signal_recompute_uses_the_frozen_five_session_warmup_boundary():
    m=module();dates=pd.bdate_range('2015-12-01',periods=70)
    b=pd.DataFrame(dict(trade_date=dates,continuous_close=100+np.random.default_rng(7).normal(size=70),
                        volume_shares=np.arange(70)+100.))
    original=m.raw_double5_hits(b)
    b.loc[b.trade_date.lt('2015-12-25'),'continuous_close']=1e12
    pd.testing.assert_series_equal(original,m.raw_double5_hits(b))


def review_module():
    name='core.quant.research.double5_sector_review'
    assert importlib.util.find_spec(name) is not None, 'D54 reviewer not implemented'
    return importlib.import_module(name)


def test_independent_label_audit_rejects_wrong_window():
    import pytest
    m=module();audit=review_module();b=bars();b['ts_code']='A'
    e=m.price_labels(b,pd.DatetimeIndex(b.trade_date)).iloc[:1].copy();e['ts_code']='A'
    e['ordinal']=0
    assert audit.audit_labels(b,e,pd.DatetimeIndex(b.trade_date))==1
    e.loc[0,'gross_return']=.999
    with pytest.raises(ValueError,match='price'):
        audit.audit_labels(b,e,pd.DatetimeIndex(b.trade_date))


def test_independent_census_audit_rejects_missing_events():
    import pytest
    m=module();audit=review_module();d=pd.bdate_range('2020-01-01',periods=50)
    signals=pd.DataFrame(dict(ts_code=['A']*3,trade_date=d[[0,1,21]],is_entry_eligible=True))
    events=m.nonoverlap_events(signals,d)
    assert audit.audit_census(signals,events,d)==2
    with pytest.raises(ValueError,match='census'):
        audit.audit_census(signals,events.iloc[:1],d)


def test_benchmark_review_preserves_joint_sector_market_missingness():
    audit=review_module();d=pd.bdate_range('2020-01-01',periods=30)
    daily=pd.DataFrame(dict(index_code='S',trade_date=d,daily_return=.01,market_return=.001))
    daily.loc[10,'daily_return']=np.nan
    e=pd.DataFrame([dict(index_code='S',ordinal=0,sector_return=np.nan,market_return=np.nan)])
    assert audit.audit_benchmarks(e,daily,d)==1
