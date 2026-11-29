from datetime import date
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from core.quant.research.broad_factors import build_broad_state, confirmed_peaks
from core.quant.research.broad_rank import rank_scores, purged_train, forward_labels
from core.quant.research.broad_rank import walk_forward_scores, screen_rankings
from core.quant.research.broad_execution import BroadPositionExecutor
from core.quant.research.broad_execution import exit_catalog, position_catalog, BroadExitRules, initial_weight
from core.quant.research.strategy_one_d31_rules import EpisodeState
from core.quant.engine.portfolio import Position


def bars(n=180):
    c = 100+np.sin(np.arange(n)/4)*8+np.arange(n)/10
    return pd.DataFrame(dict(ts_code='A',trade_date=pd.bdate_range('2020-01-01',periods=n).date,
        open=c-.3,high=c+1,low=c-1,close=c,continuous_close=c,volume_shares=100+np.arange(n)%13,
        up_limit=c*1.1,down_limit=c*.9,is_suspended=False,is_entry_eligible=True,is_tradable=True))


def test_broad_features_are_prefix_invariant_and_diverse():
    data = bars()
    a = build_broad_state(data.iloc[:150]); b = build_broad_state(data).iloc[:150]
    pd.testing.assert_frame_equal(a,b)
    assert len([c for c in a if c.startswith('f_')]) >= 45
    assert a.filter(regex='^f_').iloc[119:].notna().mean().mean() > .95


def test_confirmed_peaks_only_arrive_after_right_bars():
    p = pd.Series([1.,2.,5.,3.,2.,4.,1.])
    assert confirmed_peaks(p,2).tolist() == [False,False,False,False,True,False,False]
    assert not confirmed_peaks(p.iloc[:4],2).any()


def test_rank_missing_neutral_and_no_outcome_sorting():
    f = pd.DataFrame(dict(ts_code=['B','A','D','C'],trade_date=[date(2020,1,2)]*4,
                          rank_score=[.5]*4,f_x=[1.,2.,np.nan,3.]))
    s = rank_scores(f,'f_x',1,1)
    assert s.iloc[3] > s.iloc[1] > s.iloc[0]
    assert s.iloc[2] == .5
    assert rank_scores(f,'f_x',-1,1).iloc[0] > rank_scores(f,'f_x',-1,1).iloc[3]


def test_training_purges_labels_unavailable_at_prediction():
    f = pd.DataFrame(dict(trade_date=pd.to_datetime(['2019-12-01','2019-12-20','2020-01-01']),
                          label_date=pd.to_datetime(['2019-12-31','2020-01-03','2020-02-01']),
                          label=[.1,.2,.3]))
    assert len(purged_train(f,pd.Timestamp('2020-01-01'))) == 1


def test_forward_labels_use_next_open_and_do_not_drop_rejected_candidates():
    b = bars(30)
    keys=b.iloc[:2][['ts_code','trade_date']]
    b.loc[1,'open']=b.loc[1,'up_limit']
    labels=forward_labels(b,keys,list(b.trade_date),20)
    assert len(labels)==2
    assert labels.iloc[0].label==0 and not labels.iloc[0].entered
    expected=b.iloc[22].open/b.iloc[2].open-1-.004
    assert labels.iloc[1].label==pytest.approx(expected)


def test_catalog_has_distinct_exits_and_position_families():
    exits=exit_catalog(); positions=position_catalog()
    assert len(exits)>=25 and len({x['id'] for x in exits})==len(exits)
    assert len(positions)>=15 and len({x['id'] for x in positions})==len(positions)
    assert {'fractal','macd_div','rsi_div','upper_shadow'}.issubset({x['trigger'] for x in exits})
    assert {'fixed','atr_risk','vol_target','pyramid','scheduled'}.issubset({x['kind'] for x in positions})


def test_atr_sizing_never_leverages_and_scales_down_high_risk():
    cfg=dict(kind='atr_risk',risk=.004,initial=.1)
    assert initial_weight(cfg,dict(f_atr_pct=.01))==pytest.approx(.004/.07)
    assert initial_weight(cfg,dict(f_atr_pct=.04))==pytest.approx(.05)


def test_dynamic_exit_is_not_capped20_and_profit_gate_works():
    states={'A':EpisodeState(date(2020,1,1),date(2020,1,2),0,peak=12)}
    pos=Position(shares=100,cost_amount=1000)
    row=dict(close=10.2,continuous_close=10.2,ordinal=24,ma5=10,ma20=9,is_st_approx=False,
             x_upper_shadow=True)
    r=BroadExitRules(states,dict(id='test',trigger='upper_shadow',profit_gate=.05))
    assert r.should_exit('A',date(2020,2,3),pos,row) is None
    row['close']=11
    assert r.should_exit('A',date(2020,2,3),pos,row)=='broad_upper_shadow'
    row['close']=9.2
    assert r.should_exit('A',date(2020,2,3),pos,row)=='stop_loss'


def test_walk_forward_predictions_ignore_future_labels():
    rows=[]
    for year in (2019,2020,2021,2022):
        for day in range(1,12):
            for stock in range(5):
                rows.append(dict(ts_code=str(stock),trade_date=date(year,1,day),
                    label_date=date(year,2,day),entered=True,label=(stock-2)*.02,
                    rank_score=stock/5,f_x=stock/5,f_y=(stock+day)%7))
    f=pd.DataFrame(rows)
    a,log=walk_forward_scores(f,['f_x','f_y'],first_year=2021)
    f.loc[pd.to_datetime(f.trade_date).dt.year.ge(2021),'label']=-1
    b,_=walk_forward_scores(f,['f_x','f_y'],first_year=2021)
    mask=pd.to_datetime(f.trade_date).dt.year.eq(2021)
    pd.testing.assert_frame_equal(a.loc[mask],b.loc[mask])
    assert all(pd.Timestamp(r['max_label_date']) < pd.Timestamp(f"{r['test_year']}-01-01") for r in log)


def test_screen_keeps_every_direction_and_weight():
    f=pd.DataFrame(dict(ts_code=list('ABCD'),trade_date=[date(2021,1,1)]*4,
                        label=[.1,-.1,.2,-.2],label_date=[date(2021,2,1)]*4,
                        entered=True,rank_score=[.1,.2,.3,.4],f_x=[1,2,3,4]))
    results=screen_rankings(f,['f_x'])
    assert results.candidate_id.nunique()==7


def test_pyramid_rejected_add_does_not_advance_or_repeat():
    from tests.quant.research.test_strategy_one_d31_rules import Market
    from core.quant.engine.portfolio import Portfolio
    market=Market(); market.row['open']=10.; market.row['f_atr_pct']=.01
    market.row['low']=10.; market.row['volume_breakout']=False
    portfolio=Portfolio(1_000_000)
    portfolio.positions['A']=Position(shares=3000,cost_amount=30000,last_buy_date=date(2020,1,2))
    portfolio.cash=970000
    states={'A':EpisodeState(date(2020,1,1),date(2020,1,2),1)}
    ex=BroadPositionExecutor(lambda *a:[],states=states,raw=SimpleNamespace(_pending_exit_shares={}),
        strong_dates=set(),config=dict(id='p',kind='pyramid',initial=.03,weights=(.03,.03,.04),step=.5))
    assert len(ex(date(2020,1,3),portfolio,market))==1
    assert states['A'].filled_stage==0
    assert ex(date(2020,1,6),portfolio,market)==[]
    assert states['A'].add_failed


@pytest.mark.parametrize('reject_add',[False,True])
def test_broad_pyramid_real_fills_and_pending_stop(reject_add):
    from core.quant.engine.backtest import BacktestEngine
    from core.quant.engine.costs import CostModel
    from core.quant.research.cash_breadth_reversal_backtest import HIT_COLUMN,SCORE_COLUMN
    from core.quant.research.strategy_one_d23 import strategy_for_d23_variant
    from core.quant.research.strategy_one_d31_rules import ResearchExitRules
    from core.quant.service import _SignalExecutor
    data=bars(8)
    data[['open','close','continuous_close','high','low']]=np.array([10,10,11,11,9,9,9,9])[:,None]*np.ones((8,5))
    data['up_limit']=100.; data['down_limit']=.01; data['is_st_approx']=False
    data['volume_shares']=1e7; data['ma5']=9.;data['ma20']=12.;data['ordinal']=range(8);data['f_atr_pct']=.02
    if reject_add: data.loc[3,'up_limit']=11.
    data.loc[5,'down_limit']=9.
    days=list(data.trade_date)
    signals=pd.DataFrame(dict(ts_code=['A'],trade_date=[days[0]],**{HIT_COLUMN:[True],SCORE_COLUMN:[1.]}))
    states={};costs=CostModel()
    raw=_SignalExecutor(strategy_for_d23_variant('recent_cohort_any_loss_cap5'),signals,ResearchExitRules(states,'hold20'),costs)
    provider=BroadPositionExecutor(raw,states=states,raw=raw,strong_dates=set(),config=dict(id='p',kind='pyramid',initial=.03,weights=(.03,.03,.04),step=.5))
    result=BacktestEngine(data,1e6,costs).run(provider)
    buys=[f for f in result.fills if f.side.value=='buy']
    sells=[f for f in result.fills if f.side.value=='sell']
    assert len(buys)==(1 if reject_add else 2)
    assert buys[0].trade_date==days[1]
    assert sells[-1].trade_date==days[6]
    assert result.final_portfolio.cash>=0


def test_confirmed_divergence_requires_two_confirmed_price_peaks():
    from core.quant.research.broad_factors import peak_divergence
    price=pd.Series([1,2,5,3,2,3,6,4,3],dtype=float)
    momentum=pd.Series([1,2,5,3,2,3,4,3,2],dtype=float)
    flags=peak_divergence(price,momentum)
    assert flags.tolist()==[False]*8+[True]
    assert not peak_divergence(price.iloc[:8],momentum.iloc[:8]).any()


def test_top3_never_revives_ineligible_candidates():
    from core.quant.research.strategy_one_d32 import select_top3
    from core.quant.research.broad_rank import top_metrics
    f=pd.DataFrame(dict(ts_code=list('ABCDE'),trade_date=[date(2020,1,1)]*5,
         entry_hit=[False,True,True,True,True],rank_score=[100,.9,.8,.7,.6],
         label=[9,.1,.2,.3,.4],entered=True))
    selected=select_top3(f,f.rank_score)
    assert selected.loc[selected.entry_hit,'ts_code'].tolist()==['B','C','D']
    assert top_metrics(f,f.rank_score)['mean_return']==pytest.approx(.2)
