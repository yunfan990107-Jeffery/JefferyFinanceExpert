"""Causal higher-timeframe industry features, not final-period backfills."""
import importlib
import numpy as np
import pandas as pd
import pytest


def module():
    return importlib.import_module('core.quant.research.sector_cycle')


def daily():
    dates=pd.bdate_range('2015-01-01','2020-04-30')
    return pd.DataFrame(dict(index_code='A',trade_date=dates,daily_return=.002,market_return=.001,
        amount=1e7,volume=1e6,amount_share=.1,net_flow=1e5,large_flow=5e4,
        matched_amount=1e7,flow_coverage=1.,flow_count_coverage=1.))


def test_finished_week_is_never_visible_on_monday_or_thursday():
    source=daily();features=module().build_cycle_panel(source)
    mon=features.loc[features.trade_date.eq('2020-04-27')].iloc[0]
    thu=features.loc[features.trade_date.eq('2020-04-30')].iloc[0]
    assert mon.w_available==pd.Timestamp('2020-04-24')
    assert thu.w_available==pd.Timestamp('2020-04-24')


def test_monthly_macd_needs_twenty_six_completed_months():
    features=module().build_cycle_panel(daily())
    assert not features.loc[features.trade_date.lt('2017-02-28'),'m_ready'].any()
    assert features.loc[features.trade_date.eq('2017-02-28'),'m_ready'].all()


def test_future_changes_cannot_rewrite_past_cycle_states():
    source=daily();later=source.copy()
    later.loc[later.trade_date.gt('2020-03-17'),['daily_return','net_flow','volume']]=.5
    a=module().build_cycle_panel(source);b=module().build_cycle_panel(later)
    pd.testing.assert_frame_equal(a.loc[a.trade_date.le('2020-03-17')],b.loc[b.trade_date.le('2020-03-17')])


def test_volume_is_per_day_not_a_long_week_bias():
    features=module().build_cycle_panel(daily())
    assert np.allclose(features.loc[features.w_ready,'w_volume_ratio'].dropna(),1.)
    assert np.allclose(features.loc[features.w_ready,'w_amount_ratio'].dropna(),1.)


def test_missing_flow_is_not_zero_and_breaks_four_week_signal():
    source=daily();source.loc[source.trade_date.between('2020-04-13','2020-04-17'),'flow_coverage']=.2
    features=module().build_cycle_panel(source)
    row=features.loc[features.trade_date.eq('2020-04-24')].iloc[0]
    assert np.isnan(row.w_flow4) and not row.weekly_flow


def test_missing_price_breaks_cycle_prewarm_without_future_backfill():
    source=daily();source.loc[source.trade_date.eq('2020-04-01'),'daily_return']=np.nan
    features=module().build_cycle_panel(source)
    assert not features.loc[features.trade_date.eq('2020-04-03'),'w_ready'].iloc[0]


def test_duplicate_industry_dates_are_rejected():
    source=daily()
    with pytest.raises(ValueError,match='duplicate'):
        module().build_cycle_panel(pd.concat([source,source.iloc[:1]]))


def test_industries_are_isolated_and_missing_rank_is_neutral():
    source=daily();other=source.assign(index_code='B',daily_return=-.001)
    features=module().build_cycle_panel(pd.concat([source,other]))
    assert features.loc[features.index_code.eq('A') & features.trade_date.eq('2020-04-24'),'weekly_trend'].iloc[0]
    assert not features.loc[features.index_code.eq('B') & features.trade_date.eq('2020-04-24'),'weekly_trend'].iloc[0]
    candidates=pd.DataFrame(dict(ts_code=['x'],trade_date=pd.to_datetime(['2020-04-24']),rank_score=[.8],
        sector_price_score=[np.nan]))
    assert module().select_candidates(candidates,'sector_price_rank').iloc[0].screen_score==pytest.approx(.725)


def test_filter_applies_before_top_three_and_does_not_use_outcomes():
    frame=pd.DataFrame(dict(ts_code=list('abcde'),trade_date=pd.to_datetime(['2020-04-24']*5),
        rank_score=[1,.9,.8,.7,.6],weekly_trend=[False,False,True,True,True],label_net_return=[1,1,-1,-1,-1]))
    selected=module().select_candidates(frame,'weekly_trend')
    assert selected.ts_code.tolist()==list('cde')
    pd.testing.assert_frame_equal(selected,module().select_candidates(frame.drop(columns='label_net_return'),'weekly_trend').assign(label_net_return=-1)[selected.columns])


def test_blocked_candidates_are_not_zero_return_trades():
    runner=importlib.import_module('core.quant.research.strategy_one_d52')
    selected=pd.DataFrame(dict(ts_code=['a','b','c'],trade_date=pd.to_datetime(['2022-01-03']*3),
        label_status=['closed','blocked_by_position','open'],label_net_return=[.1,np.nan,np.nan],
        index_code=['X','X','Y']))
    row=runner.selection_statistics(selected).loc[lambda f:f.period.eq('2021-2024')].iloc[0]
    assert row.selected==3 and row.closed==1 and row.closed_fraction==pytest.approx(1/3)
    assert row.mean_return==pytest.approx(.1) and row.win_rate==1.


def test_account_gate_requires_every_period_not_just_best_recent_year():
    runner=importlib.import_module('core.quant.research.strategy_one_d52')
    rows=[]
    for policy in ('baseline','weekly_trend'):
        for period in ('2016-2020','2021-2024','2025-2026'):
            rows.append(dict(policy=policy,period=period,closed=100,closed_fraction=.6,
                win_rate=.5 if policy=='baseline' else .6,mean_return=.03 if policy=='baseline' else .04))
    table=pd.DataFrame(rows)
    assert runner.authorized_candidates(table)==['weekly_trend']
    table.loc[table.policy.eq('weekly_trend') & table.period.eq('2016-2020'),'mean_return']=.02
    assert runner.authorized_candidates(table)==[]


def test_flow_aggregation_uses_matching_subset_units_and_historical_intervals(tmp_path,monkeypatch):
    import duckdb
    from types import SimpleNamespace
    runner=importlib.import_module('core.quant.research.strategy_one_d52')
    dates=pd.to_datetime(['2016-01-04','2016-01-05'])
    labels=pd.DataFrame(dict(ts_code=['600001.SH']*2,trade_date=dates))
    path=tmp_path/'keys.parquet';labels.to_parquet(path,index=False);monkeypatch.setattr(runner,'SOURCE',path)
    connection=duckdb.connect()
    try:
        frames={
            'raw_industry_member':pd.DataFrame(dict(ts_code=['600001.SH','600001.SH','600002.SH'],
                index_code=['X','Y','X'],in_date=pd.to_datetime(['2016-01-01','2016-01-05','2016-01-01']),
                out_date=pd.to_datetime(['2016-01-05',None,None]))),
            'industry_state_daily':pd.DataFrame(dict(index_code=['X','Y'],trade_date=dates,
                feature_version='industry.sw_l1.v1',universe_id='mainboard',
                payload_json='{"industry_daily_return_equal_weight":0.01,"industry_amount_share":0.1}')),
            'market_state_daily':pd.DataFrame(dict(trade_date=dates,feature_version='market.v1',
                universe_id='mainboard',payload_json='{"market_daily_return_ew":0.0}')),
            'raw_daily':pd.DataFrame(dict(ts_code=['600001.SH','600002.SH','600001.SH'],
                trade_date=[dates[0],dates[0],dates[1]],amount=100.,vol=10.)),
            'raw_moneyflow':pd.DataFrame(dict(ts_code=['600001.SH','600002.SH','600001.SH'],
                trade_date=[dates[0],dates[0],dates[1]],net_mf_amount=[2.,999.,3.],
                buy_lg_amount=[1.,np.nan,1.],buy_elg_amount=.5,sell_lg_amount=.3,sell_elg_amount=.2)),
            'raw_fina_indicator':pd.DataFrame({'ts_code':['600001.SH']})}
        for name,frame in frames.items():
            connection.register(name,frame)
        data,mapping,_=runner.load_inputs(SimpleNamespace(connection=connection,data_version=lambda:'test'))
        row=data.loc[data.index_code.eq('X')].iloc[0]
        assert row.amount==200000 and row.volume==2000
        assert row.net_flow==20000 and row.large_flow==10000 and row.matched_amount==100000
        assert row.flow_coverage==.5 and row.flow_count_coverage==.5
        assert mapping.sort_values('trade_date').index_code.tolist()==['X','Y']
    finally:
        connection.close()


def test_board_labels_start_at_next_close_have_no_truncated_tail():
    board=importlib.import_module('core.quant.research.sector_forward')
    source=daily().iloc[:30].copy()
    labels=board.forward_labels(source,horizons=(20,))
    assert labels.iloc[0].forward20==pytest.approx(1.002**20-1-(1.001**20-1))
    assert labels.iloc[0].target20==source.iloc[21].trade_date
    assert labels.iloc[9:].forward20.isna().all()
    changed=source.copy();changed.loc[changed.index[:2],'daily_return']=.5
    assert board.forward_labels(changed,horizons=(20,)).iloc[0].forward20==pytest.approx(labels.iloc[0].forward20)


def test_board_missing_flow_is_not_a_negative_control():
    board=importlib.import_module('core.quant.research.sector_forward')
    frame=pd.DataFrame(dict(w_ready=[True,True],m_ready=[True,True],weekly_flow=[False,False],
        w_flow4=[np.nan,-.1],w_large_flow4=[np.nan,-.1]))
    high,low=board.state_groups(frame,'weekly_flow')
    assert high.tolist()==[False,False] and low.tolist()==[False,True]


def test_board_future_missing_return_does_not_become_flat():
    board=importlib.import_module('core.quant.research.sector_forward')
    source=daily().iloc[:40].copy();source.loc[source.index[8],'daily_return']=np.nan
    labels=board.forward_labels(source,horizons=(20,))
    assert np.isnan(labels.iloc[0].forward20)
    assert np.isfinite(labels.iloc[9].forward20)


def test_independent_cycle_review_detects_changed_confirmation():
    review=importlib.import_module('core.quant.research.sector_cycle_review')
    source=daily();features=module().build_cycle_panel(source)
    assert review.validate_cycles(source,features)==len(features)
    bad=features.copy();bad.loc[bad.index[-1],'weekly_trend']=False
    with pytest.raises(ValueError,match='cycle'):
        review.validate_cycles(source,bad)


def test_independent_forward_review_detects_wrong_target_day():
    review=importlib.import_module('core.quant.research.sector_cycle_review')
    board=importlib.import_module('core.quant.research.sector_forward')
    source=daily().iloc[:90];labels=board.forward_labels(source)
    assert review.validate_forward(source,labels)==len(labels)
    labels.loc[0,'target20']=labels.loc[1,'target20']
    with pytest.raises(ValueError,match='forward'):
        review.validate_forward(source,labels)
