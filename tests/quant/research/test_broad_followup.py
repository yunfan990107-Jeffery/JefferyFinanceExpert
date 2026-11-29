import pandas as pd

from core.quant.research.broad_followup import discovery_shortlist,blend_learned,EarlyExitOverlay
from core.quant.research.broad_audit import original_order_id


def test_shortlist_ignores_future_results_and_diversifies_families():
    rows=[dict(candidate_id='baseline',period='2016-2020',win_rate=.5,mean_return=.01,entered=100,mean_daily_win=.5,opportunity_mean=.01)]
    for name,score in [('f_slope10:-1:0.5',.55),('f_slope20:-1:0.5',.54),('f_volume1_5:1:0.25',.53)]:
        rows.append(dict(candidate_id=name,period='2016-2020',win_rate=score,mean_return=.02,entered=100,mean_daily_win=score,opportunity_mean=.02))
    frame=pd.DataFrame(rows)
    before=discovery_shortlist(frame)
    future=frame.assign(period='2025-2026',mean_daily_win=1.)
    after=discovery_shortlist(pd.concat([frame,future],ignore_index=True))
    assert before==after
    assert [r['feature'] for r in before]==['f_slope10','f_volume1_5']


def test_blend_keeps_pre_learning_dates_unchanged():
    frame=pd.DataFrame(dict(trade_date=pd.to_datetime(['2020-01-01','2021-01-01','2021-01-01']),rank_score=[.8,.2,.9]))
    result=blend_learned(frame,pd.Series([100.,3.,1.]),.5)
    assert result.iloc[0]==.8
    assert result.iloc[1]==.6
    assert result.iloc[2]==.7


def test_exit_overlay_keeps_day20_control_and_can_exit_earlier():
    from datetime import date
    from core.quant.research.strategy_one_d31_rules import EpisodeState
    from core.quant.engine.portfolio import Position
    states={'A':EpisodeState(date(2020,1,1),date(2020,1,2),0)}
    rule=EarlyExitOverlay(states,dict(trigger='upper_shadow',profit_gate=.05))
    position=Position(shares=100,cost_amount=1000)
    bar=dict(close=10.2,continuous_close=10.2,ma5=10,ma20=9,is_st_approx=False,ordinal=18)
    assert rule.should_exit('A',date(2020,1,20),position,bar) is None
    bar['ordinal']=19
    assert rule.should_exit('A',date(2020,1,21),position,bar)=='max_holding'
    bar.update(ordinal=10,close=11.,x_upper_shadow=True)
    assert rule.should_exit('A',date(2020,1,13),position,bar)=='broad_upper_shadow'


def test_partial_persistent_fill_maps_to_initial_signal():
    assert original_order_id('ord-00001488:r20260708:r20260709')=='ord-00001488'
    assert original_order_id('ord-00001488')=='ord-00001488'
    assert original_order_id('other:rnote')=='other:rnote'


def test_controlled_frontier_includes_the_top3_comparator():
    from core.quant.research.broad_review import controlled_frontier
    frame=pd.DataFrame([
        dict(candidate_id='d23_baseline',annualized_return=.16,max_drawdown=.20),
        dict(candidate_id='top3_baseline',annualized_return=.17,max_drawdown=.18),
        dict(candidate_id='wf_test',annualized_return=.15,max_drawdown=.18),
        dict(candidate_id='position_test',annualized_return=.10,max_drawdown=.10),
    ])
    result=controlled_frontier(frame).set_index(['family','candidate_id'])
    assert not result.loc[('rank','wf_test'),'pareto']
    assert result.loc[('rank','top3_baseline'),'pareto']
    assert result.loc[('position','position_test'),'pareto']


def test_log_delta_rejects_missing_calendar_rows():
    import pytest
    from core.quant.research.broad_review import paired_log_returns
    a=pd.DataFrame(dict(trade_date=['2020-01-01','2020-01-02','2020-01-03'],equity=[100,110,121]))
    assert paired_log_returns(a,a).eq(0).all()
    with pytest.raises(ValueError,match='calendar'):
        paired_log_returns(a,a.iloc[:2])
