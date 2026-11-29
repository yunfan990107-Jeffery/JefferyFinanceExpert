"""D53 anticipatory board signals, not retrospective strong-sector selection."""
import importlib
import numpy as np
import pandas as pd
import pytest


def module():
    return importlib.import_module('core.quant.research.sector_prelaunch')


def factor_rows(n=1):
    return pd.DataFrame(dict(index_code=[str(i) for i in range(n)],trade_date=pd.Timestamp('2021-01-08'),
        ordinal=200,ready120=True,w_ready=True,m_ready=True,weekly_trend=False,
        return5=.01,return20=-.01,return60=-.05,return120=-.1,price=100.,prior_high20=102.,
        previous_price=99.,previous_high20=102.,vol20=.005,vol60=.01,width20=.05,
        up_amount10=.6,flow_change10=.01,large_change10=.005,share_ratio5_20=1.1,
        w_hist=-1.,w_hist_step=.1,w_hist_step_prev=.1,m_hist_step=.1,w_close=100.,m_close=100.,
        breadth20=.4,breadth_change5=.15,daily_return=.01,amount_ratio20=1.3))


def test_already_strong_is_explicitly_excluded():
    frame=factor_rows();assert module().common_pool(frame).iloc[0]
    for key,value in [('weekly_trend',True),('return5',.04),('return20',.06),('return60',.11),('return120',.21)]:
        changed=frame.copy();changed.loc[0,key]=value
        assert not module().common_pool(changed).iloc[0]


def test_extreme_downtrend_is_not_assumed_to_be_accumulation():
    frame=factor_rows();frame.loc[0,'return60']=-.4
    assert not module().common_pool(frame).iloc[0]


def test_cycle_change_uses_distinct_weeks_not_repeated_daily_values():
    frame=pd.DataFrame(dict(index_code='A',trade_date=pd.bdate_range('2021-01-04',periods=5),
        w_available=pd.to_datetime(['2020-12-25']*2+['2021-01-01']*2+['2021-01-08']),
        w_hist=[-2.,-2.,-1.,-1.,-.5],m_available=pd.Timestamp('2020-12-31'),m_hist=-1.))
    out=module().attach_cycle_changes(frame)
    assert out.w_hist_step.iloc[2:4].tolist()==[1.,1.]
    assert out.w_hist_step.iloc[-1]==.5 and out.w_hist_step_prev.iloc[-1]==1.


def test_macd_warning_is_before_positive_histogram_confirmation():
    out=module().make_flags(factor_rows())
    assert out.macd_turn.iloc[0]
    frame=factor_rows();frame.loc[0,'w_hist']=.1
    assert not module().make_flags(frame).macd_turn.iloc[0]


def test_flow_improvement_does_not_require_absolute_positive_flow():
    frame=factor_rows();frame['flow_level10']=-.1
    assert module().make_flags(frame).flow_lead.iloc[0]
    frame.loc[0,'flow_change10']=np.nan
    out=module().make_flags(frame)
    assert not out.flow_lead.iloc[0] and not out.eligible_flow_lead.iloc[0]


def test_prelaunch_is_below_resistance_and_probe_is_separately_marked():
    frame=factor_rows();frame.loc[0,'price']=103.
    out=module().make_flags(frame)
    assert out.early_probe.iloc[0] and not out.quiet_accumulation.iloc[0]
    assert not out.macd_turn.iloc[0] and not out.flow_lead.iloc[0]


def test_rank_requires_ten_complete_candidates_and_does_not_split_ties():
    assert not module().make_flags(factor_rows(9)).prelaunch_rank.any()
    assert not module().make_flags(factor_rows(15)).prelaunch_rank.any()


def test_persistent_signal_does_not_create_unlimited_events_and_cooldown_is_past_only():
    frame=pd.DataFrame(dict(index_code='A',trade_date=pd.bdate_range('2021-01-04',periods=125),
        ordinal=range(125),macd_turn=False))
    frame.loc[[0,1,20,60,61,120],'macd_turn']=True
    out=module().extract_events(frame,policies=('macd_turn',))
    assert out.ordinal.tolist()==[0,60,120]


def test_duplicate_feature_keys_rejected():
    source=factor_rows();cycles=pd.DataFrame()
    with pytest.raises(ValueError,match='duplicate'):
        module().build_features(pd.concat([source,source]),cycles)


def history(n=100):
    return pd.DataFrame(dict(index_code='A',trade_date=pd.bdate_range('2020-01-02',periods=n),
        daily_return=.004,market_return=.001))


def test_launch_success_has_terminal_relative_and_path_risk_requirements():
    labels=importlib.import_module('core.quant.research.sector_launch_labels')
    out=labels.build_labels(history())
    assert out.iloc[0].launch60==1 and out.iloc[0].drawdown60==0
    assert out.iloc[0].return60==pytest.approx(1.004**60-1)
    assert out.iloc[0].hit10_60==24
    source=history();source.loc[2,'daily_return']=-.2;source.loc[3:,'daily_return']=.008
    assert labels.build_labels(source).iloc[0].launch60==0


def test_future_targets_start_after_next_close_and_incomplete_tail_is_missing():
    labels=importlib.import_module('core.quant.research.sector_launch_labels')
    source=history();out=labels.build_labels(source)
    changed=source.copy();changed.loc[:1,'daily_return']=.5
    assert labels.build_labels(changed).iloc[0].return60==pytest.approx(out.iloc[0].return60)
    assert out.iloc[0].target60==source.iloc[61].trade_date
    assert out.iloc[39:].launch60.isna().all()


def test_missing_future_price_or_market_return_does_not_become_failed_launch():
    labels=importlib.import_module('core.quant.research.sector_launch_labels')
    for key in ('daily_return','market_return'):
        source=history();source.loc[20,key]=np.nan
        out=labels.build_labels(source)
        assert np.isnan(out.iloc[0].launch60) and np.isnan(out.iloc[0].return60)


def test_full_features_and_flags_do_not_change_when_future_changes():
    from core.quant.research.sector_cycle import build_cycle_panel
    dates=pd.bdate_range('2017-01-02',periods=850)
    source=pd.DataFrame(dict(index_code='A',trade_date=dates,daily_return=np.sin(np.arange(850)/20)*.001,
        market_return=.0001,amount=1e7,volume=1e6,amount_share=.1,net_flow=-1e5,
        large_flow=-5e4,matched_amount=1e7,flow_coverage=1.,flow_count_coverage=1.,breadth20=.3))
    out=module().build_features(source,build_cycle_panel(source))
    changed=source.copy();changed.loc[changed.index>600,['daily_return','net_flow','amount']]=.5
    later=module().build_features(changed,build_cycle_panel(changed))
    pd.testing.assert_frame_equal(out.loc[out.ordinal.le(600)],later.loc[later.ordinal.le(600)])


def test_controls_are_same_day_eligible_unselected_and_missing_is_not_zero():
    runner=importlib.import_module('core.quant.research.strategy_one_d53')
    day=pd.Timestamp('2021-01-08')
    features=pd.DataFrame(dict(index_code=list('ABCDE'),trade_date=day,eligible_macd_turn=True,
        macd_turn=[True,False,False,False,False]))
    labels=pd.DataFrame(dict(index_code=list('ABCDE'),trade_date=day,excess20=[.1,.02,.03,.04,np.nan],
        excess60=[.2,.05,.06,.07,np.nan],launch60=[1.,0.,1.,0.,np.nan]))
    events=pd.DataFrame(dict(index_code=['A'],trade_date=day,policy='macd_turn'))
    out=runner.match_controls(features,labels,events,policies=('macd_turn',))
    assert out.iloc[0].control_n_excess20==3
    assert out.iloc[0].delta_excess20==pytest.approx(.07)
    assert out.iloc[0].delta_launch60==pytest.approx(2/3)
    labels.loc[labels.index_code.eq('B'),'excess20']=np.nan
    assert np.isnan(runner.match_controls(features,labels,events,policies=('macd_turn',)).iloc[0].delta_excess20)


def test_target_columns_are_not_confused_with_backward_returns():
    runner=importlib.import_module('core.quant.research.strategy_one_d53')
    day=pd.Timestamp('2021-01-08')
    features=pd.DataFrame(dict(index_code=list('ABCD'),trade_date=day,return20=-.05,
        eligible_flow_lead=True,flow_lead=[True,False,False,False]))
    labels=pd.DataFrame(dict(index_code=list('ABCD'),trade_date=day,return20=.1,
        excess20=.05,excess60=.1,launch60=1.))
    events=pd.DataFrame(dict(index_code=['A'],trade_date=day,policy='flow_lead'))
    out=runner.match_controls(features,labels,events,policies=('flow_lead',))
    assert out.iloc[0].future_return20==.1


def test_finite_seeded_monthly_histogram_does_not_bypass_monthly_prewarm():
    frame=factor_rows(15);frame['flow_change10']=np.linspace(.001,.02,15)
    assert module().make_flags(frame).prelaunch_rank.any()
    frame['m_ready']=False
    out=module().make_flags(frame)
    assert not out.eligible_prelaunch_rank.any() and not out.prelaunch_rank.any()


def test_independent_prelaunch_review_rejects_an_invented_signal():
    review=importlib.import_module('core.quant.research.sector_prelaunch_review')
    flags=module().make_flags(factor_rows(15))
    events=module().extract_events(flags)
    assert review.validate_events(flags,events)==len(events)
    flags.loc[0,'weekly_trend']=True
    with pytest.raises(ValueError,match='prelaunch'):
        review.validate_events(flags,events)


def test_independent_launch_path_review_rejects_changed_success_label():
    review=importlib.import_module('core.quant.research.sector_prelaunch_review')
    labels=importlib.import_module('core.quant.research.sector_launch_labels').build_labels(history())
    assert review.validate_labels(history(),labels)==len(labels)
    labels.loc[0,'launch60']=0.
    with pytest.raises(ValueError,match='launch'):
        review.validate_labels(history(),labels)


def test_seal_registry_read_preserves_unicode_workspace_path(tmp_path):
    review=importlib.import_module('core.quant.research.sector_prelaunch_review')
    path=tmp_path/'registry.json'
    path.write_text('{"path":"C:/Users/Jeffery/私人文件/source.py"}',encoding='utf-8')
    assert review.read_json(path)['path']=='C:/Users/Jeffery/私人文件/source.py'
