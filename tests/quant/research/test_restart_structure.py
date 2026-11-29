"""D55 fixed causal structure boundaries, before implementation."""
import importlib
import numpy as np
import pandas as pd
import pytest


def module():
    name='core.quant.research.restart_structure'
    assert importlib.util.find_spec(name) is not None, 'D55 not implemented'
    return importlib.import_module(name)


def quotes():
    n=100;dates=pd.bdate_range('2020-01-01',periods=n)
    close=np.full(n,100.)
    close[66:76]=np.linspace(101,110,10)
    close[76:91]=np.linspace(111,130,15)
    close[91:96]=[129.,127.,125.,123.,123.]
    close[96:]=[126.,125.,126.,127.]
    volume=np.full(n,1000.)
    volume[66:91]=2000.
    volume[91:96]=1000.
    return pd.DataFrame(dict(ts_code='A',trade_date=dates,continuous_close=close,volume_shares=volume))


def stock_features(b=None, positions=(96,)):
    m=module();b=quotes() if b is None else b
    keys=pd.DataFrame(dict(ts_code='A',trade_date=b.trade_date.iloc[list(positions)].to_numpy()))
    return m.stock_features(b,keys,pd.DatetimeIndex(b.trade_date))


def sector_input(n=150,anchor=125):
    dates=pd.bdate_range('2020-01-01',periods=n)
    flags=np.zeros(n,bool);flags[anchor]=True
    return pd.DataFrame(dict(index_code='S',trade_date=dates,ordinal=np.arange(n),early_probe=flags,
        price=100+np.arange(n)*.01,return20=.01,return60=.02,ready120=True,w_ready=True))


def test_known_push_and_contracting_pullback_is_detected():
    f=stock_features().iloc[0]
    assert f.stock_ready and f.pullback
    assert f.peak_age==6 and f.pullback_days==5
    assert np.isclose(f.pullback_depth,1-123/130)
    assert np.isclose(f.volume_contraction,.5)


def test_signal_day_pop_cannot_rewrite_prior_relative_returns_or_peak():
    b=quotes();a=stock_features(b).iloc[0]
    b.loc[96,'continuous_close']=200.
    z=stock_features(b).iloc[0]
    assert a.prior_return20==z.prior_return20 and a.prior_return60==z.prior_return60
    assert a.peak_date==z.peak_date and not z.pullback


def test_future_mutation_and_prefix_leave_past_features_unchanged():
    b=quotes();a=stock_features(b)
    changed=b.copy();changed.loc[97:,'continuous_close']=1e9;changed.loc[97:,'volume_shares']=1e9
    pd.testing.assert_frame_equal(a,stock_features(changed))
    short=b.iloc[:97].copy();keys=pd.DataFrame(dict(ts_code=['A'],trade_date=[short.trade_date.iloc[-1]]))
    pd.testing.assert_frame_equal(a,module().stock_features(short,keys,pd.DatetimeIndex(short.trade_date)))


def test_no_contraction_is_not_healthy_pullback():
    b=quotes();b.loc[91:95,'volume_shares']=2500.
    assert not stock_features(b).pullback.iloc[0]


def test_missing_calendar_quote_is_not_compressed_away():
    b=quotes();keys=pd.DataFrame(dict(ts_code=['A'],trade_date=[b.trade_date.iloc[96]]))
    f=module().stock_features(b.drop(index=85),keys,pd.DatetimeIndex(b.trade_date))
    assert not f.stock_ready.iloc[0] and not f.pullback.iloc[0]


def test_tied_peaks_take_most_recent_so_one_day_dip_is_not_pullback():
    b=quotes();b.loc[95,'continuous_close']=130.
    f=stock_features(b).iloc[0]
    assert f.peak_age==1 and not f.pullback


def test_sector_anchor_is_past_only_and_expires_after_twenty_days():
    m=module();s=sector_input();out=m.sector_context(s)
    assert not out.sector_probe.iloc[125]
    assert out.sector_probe.iloc[126] and out.sector_probe.iloc[145]
    assert not out.sector_probe.iloc[146]
    assert out.anchor_date.iloc[126]==s.trade_date.iloc[125]


def test_sector_prior_returns_exclude_today_and_future_anchor():
    m=module();s=sector_input();a=m.sector_context(s)
    s.loc[126,'return20']=.5;s.loc[127:,'early_probe']=True
    z=m.sector_context(s)
    assert a.sector_prior20.iloc[126]==z.sector_prior20.iloc[126]
    pd.testing.assert_frame_equal(a.iloc[:126],z.iloc[:126])


def test_policies_require_both_horizons_relative_strength():
    m=module();f=pd.DataFrame(dict(stock_ready=[True]*3,sector_ready=[True]*3,
        prior_return20=[.10,.10,.10],prior_return60=[.20,.20,.20],sector_prior20=[.05,.10,.05],
        sector_prior60=[.10,.10,.25],pullback=[True]*3,sector_probe=[True]*3,
        peak_date=pd.to_datetime(['2020-01-10']*3),anchor_date=pd.to_datetime(['2020-01-09']*3)))
    out=m.apply_policies(f)
    assert out.relative_strength.tolist()==[True,False,False]
    assert out.full.tolist()==[True,False,False]


def test_full_rejects_stock_peak_before_sector_anchor():
    m=module();f=pd.DataFrame(dict(stock_ready=[True],sector_ready=[True],prior_return20=[.1],
        prior_return60=[.2],sector_prior20=[0.],sector_prior60=[0.],pullback=[True],sector_probe=[True],
        peak_date=[pd.Timestamp('2020-01-08')],anchor_date=[pd.Timestamp('2020-01-09')]))
    out=m.apply_policies(f)
    assert out.relative_pullback.iloc[0] and out.probe_relative.iloc[0] and not out.full.iloc[0]


def test_ineligible_missing_data_cannot_become_negative_control():
    m=module();f=pd.DataFrame(dict(ready=[True,True,False],relative_strength=[True,False,False],
        pullback=[False]*3,relative_pullback=[False]*3,sector_probe=[False]*3,probe_relative=[False]*3,full=[False]*3))
    high,low=m.contrast_masks(f,'relative_strength')
    assert high.tolist()==[True,False,False] and low.tolist()==[False,True,False]


def test_same_day_matched_comparison_weights_industries_not_stock_counts():
    m=module();day=pd.Timestamp('2020-01-01');rows=[]
    for industry,hit,value,count in [('A',True,1.,10),('B',True,0.,1),('C',False,0.,1),('D',False,0.,1)]:
        rows.extend(dict(trade_date=day,index_code=industry,ready=True,relative_strength=hit,pullback=False,
            relative_pullback=False,sector_probe=False,probe_relative=False,full=False,
            net_return=value,close_excess=value) for _ in range(count))
    d=m.matched_contrasts(pd.DataFrame(rows),minimum_industries=2)
    row=d.loc[d.contrast.eq('relative_strength')].iloc[0]
    assert row['mean']==.5 and row['win']==.5 and row['excess']==.5


def test_observation_gate_rejects_unconfirmed_positive_descriptions():
    name='core.quant.research.strategy_one_d55'
    assert importlib.util.find_spec(name) is not None, 'D55 runner not implemented'
    runner=importlib.import_module(name);policies=module().POLICIES;contrasts=module().CONTRASTS
    periods=['2016-2020','2021-2024','2025-2026']
    summary=pd.DataFrame([dict(policy=p,period=t,mature=200,mean_return=.02,sample='all_observations')
        for p in policies for t in periods])
    intervals=pd.DataFrame([dict(contrast=p,period=t,metric=m,estimate=.01,observed_dates=40,holm_p=1.)
        for p in contrasts for t in periods for m in ('mean','win','excess')])
    result=runner.observation_gates(summary,intervals)
    assert not any(v['observation_candidate'] for v in result.values())


def test_observation_gate_rejects_small_samples_even_if_pvalue_small():
    name='core.quant.research.strategy_one_d55'
    assert importlib.util.find_spec(name) is not None, 'D55 runner not implemented'
    runner=importlib.import_module(name);policies=module().POLICIES;contrasts=module().CONTRASTS
    periods=['2016-2020','2021-2024','2025-2026']
    summary=pd.DataFrame([dict(policy=p,period=t,mature=3,mean_return=.02,sample='all_observations')
        for p in policies for t in periods])
    intervals=pd.DataFrame([dict(contrast=p,period=t,metric=m,estimate=.01,observed_dates=2,holm_p=.01)
        for p in contrasts for t in periods for m in ('mean','win','excess')])
    result=runner.observation_gates(summary,intervals)
    assert not any(v['observation_candidate'] for v in result.values())


def reviewer():
    name='core.quant.research.restart_structure_review'
    assert importlib.util.find_spec(name) is not None, 'D55 reviewer not implemented'
    return importlib.import_module(name)


def test_independent_stock_review_rejects_tampered_prior_return():
    b=quotes();f=stock_features(b)
    assert reviewer().audit_stock_features(b,f,pd.DatetimeIndex(b.trade_date))==1
    f.loc[0,'prior_return20']+=.1
    with pytest.raises(ValueError,match='stock'):
        reviewer().audit_stock_features(b,f,pd.DatetimeIndex(b.trade_date))


def test_independent_sector_review_rejects_future_anchor():
    s=sector_input();f=module().sector_context(s)
    assert reviewer().audit_sector_context(s,f)==len(s)
    f.loc[126,'anchor_date']=s.trade_date.iloc[140]
    with pytest.raises(ValueError,match='sector'):
        reviewer().audit_sector_context(s,f)
