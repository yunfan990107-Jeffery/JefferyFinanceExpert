import importlib
from dataclasses import asdict
import numpy as np
import pandas as pd
import pytest
from core.quant.contracts import OrderRequest,OrderSide
from core.quant.engine.costs import CostModel
from core.quant.engine.corporate_actions import CorporateActionBook


def labels():return importlib.import_module('core.quant.research.startup_policy_labels')
def policy():return importlib.import_module('core.quant.research.startup_risk_policy')


def test_policy_target_uses_twenty_day_cashflow_and_three_path_maturity():
    p=pd.DataFrame([dict(episode_id='e',age=3,trade_date='2020-01-03',target=99.,maturity_date='2099-01-01')])
    paths=pd.DataFrame([dict(episode_id='e',scenario=s,status='complete',maturity_date=d,
        economic_return_pct=r,age_at_request=20,exit_reason='max_holding')
        for s,d,r in [('pure_h3','2020-01-04',1.),('pure_h5','2020-01-06',2.),
                      ('risk7_h20','2020-01-30',4.),('risk7_h40','2020-02-28',10.)]])
    result=labels().build_labels(p,paths)
    assert result.iloc[0].target==pytest.approx(.03)
    assert result.iloc[0].maturity_date=='2020-01-30'
    paths.loc[paths.scenario.eq('pure_h5'),'status']='censored'
    assert labels().build_labels(p,paths).empty


def test_target_excludes_prior_original_stop():
    p=pd.DataFrame([dict(episode_id='e',age=3,trade_date='2020-01-03')])
    paths=pd.DataFrame([dict(episode_id='e',scenario=s,status='complete',maturity_date='2020-01-30',
        economic_return_pct=0.,age_at_request=3,exit_reason='stop_loss')
        for s in ['pure_h3','pure_h5','risk7_h20']])
    assert labels().build_labels(p,paths).empty


def test_weighted_quantile_and_fixed_logistic_are_deterministic():
    m=labels()
    assert m.weighted_quantile([.1,.2,.8],[1.,1.,8.],.8)==.8
    x=np.array([[-2.],[-1.],[1.],[2.]])
    model=m.fit_logistic(x,np.array([0,0,1,1]),np.ones(4))
    predictions=m.predict_logistic(model,x)
    assert predictions[0]<predictions[-1] and np.isfinite(predictions).all()
    assert m.fit_logistic(x,np.array([0,0,1,1]),np.ones(4))==model


def fixture():
    days=list(pd.bdate_range('2021-01-04',periods=10).date)
    b=pd.DataFrame(dict(ts_code=['A']*10,trade_date=days,ordinal=range(10),open=100.,high=101.,low=99.,
        close=100.,continuous_close=100.,volume_shares=1e6,up_limit=1000.,down_limit=1.,
        is_suspended=False,is_tradable=True,is_entry_eligible=True,is_st_approx=False,low_volatility=-.01,
        market_breadth60=.3,market_change5=.01))
    def raw(day,portfolio,market):
        if day==days[0]:return [OrderRequest('buy','A',OrderSide.BUY,day,day,1000,reason='entry')]
        p=portfolio.positions.get('A')
        if day==days[7] and p and p.shares>0:
            return [OrderRequest('full','A',OrderSide.SELL,day,day,p.shares,persistent=True,reason='max_holding')]
        return []
    # A constant score above the threshold; feature vector must still be observed.
    model=dict(family='ridge',center=[0.]*5,scale=[1.]*5,
        mean=dict(intercept=0.,coef=[0.]*5),risk=dict(intercept=.8,coef=[0.]*5))
    models={2021:dict(model=model,threshold=.5)}
    return days,b,raw,models


def run_fixture(b=None,raw=None,actions=None,models=None):
    m=policy();days,bars,provider,fits=fixture()
    bars=bars if b is None else b
    overlay=m.StartupRiskPolicy(provider if raw is None else raw,bars,fits if models is None else models,'risk25')
    engine=m.RiskPolicyEngine(bars,1e6,CostModel(),corporate_actions=CorporateActionBook(
        pd.DataFrame() if actions is None else actions),cancelled=overlay.cancelled)
    result=engine.run(overlay)
    return days,overlay,engine,result


def test_actual_entry_clock_next_open_one_trim_and_remaining_exit():
    days,overlay,engine,result=run_fixture()
    trims=[f for f in result.fills if f.reason=='startup_risk25']
    assert len(trims)==1 and trims[0].quantity==200 and trims[0].trade_date==days[4]
    assert len(overlay.requests)==1 and overlay.requests[0]['age']==3
    assert result.fills[-1].quantity==800 and result.fills[-1].reason=='max_holding'
    assert overlay.samples[0]['age']==3 and overlay.samples[0]['entry_date']==days[1]


def test_original_full_exit_precedes_trim():
    days,b,raw,models=fixture()
    def original(day,portfolio,market):
        orders=raw(day,portfolio,market)
        if day==days[3]:orders.append(OrderRequest('stop','A',OrderSide.SELL,day,day,1000,persistent=True,reason='stop_loss'))
        return orders
    _,overlay,_,result=run_fixture(raw=original)
    assert not overlay.requests
    assert result.fills[-1].reason=='stop_loss' and result.fills[-1].trade_date==days[4]


def test_pending_trim_is_cancelled_when_original_stop_takes_over():
    days,b,raw,models=fixture()
    b.loc[4,'is_suspended']=True
    def original(day,portfolio,market):
        orders=raw(day,portfolio,market)
        if day==days[4]:orders.append(OrderRequest('stop','A',OrderSide.SELL,day,day,1000,persistent=True,reason='stop_loss'))
        return orders
    _,overlay,_,result=run_fixture(b=b,raw=original)
    assert len(overlay.cancelled)==1
    assert not [f for f in result.fills if f.reason=='startup_risk25']
    assert result.fills[-1].quantity==1000 and result.fills[-1].reason=='stop_loss'


def test_partial_trim_does_not_repeat_at_day_five():
    days,b,raw,models=fixture();b.loc[4:6,'volume_shares']=1000
    _,overlay,_,result=run_fixture(b=b)
    assert len(overlay.requests)==1
    assert sum(f.quantity for f in result.fills if f.reason=='startup_risk25')==200


def test_pending_stock_cost_is_preserved_after_trim():
    days,b,raw,models=fixture()
    actions=pd.DataFrame([dict(ts_code='A',record_date=days[2],ex_date=days[3],pay_date=days[3],
        div_listdate=days[6],cash_div=0.,stk_div=.5)])
    _,overlay,engine,result=run_fixture(actions=actions)
    snapshots=[x for x in overlay.samples if x['age']==5]
    assert snapshots[0]['average_cost']==pytest.approx(result.fills[0].price*(1+.00025+.00001)/1.5)
    assert engine.cost_repairs and snapshots[0]['total_shares']==1300


def test_future_bars_do_not_change_day_three_decision():
    days,b,raw,models=fixture()
    _,a,_,_=run_fixture(b=b)
    changed=b.copy();changed.loc[changed.trade_date.gt(days[3]),'close']=200.
    _,c,_,_=run_fixture(b=changed)
    assert a.requests[0]==c.requests[0]


def test_placebo_selection_is_permutation_invariant_and_not_score_order():
    m=policy()
    rows=[dict(ts_code=str(i),entry_date='2021-01-04',risk_prediction=.9 if i==0 else .1,age=3) for i in range(10)]
    a=m.choose_states(rows,'placebo25','2021-01-06',.5)
    b=m.choose_states(list(reversed(rows)),'placebo25','2021-01-06',.5)
    assert [x['ts_code'] for x in a]==[x['ts_code'] for x in b]
    assert len(a)==1 and a[0]['ts_code']!='0'


def test_account_runner_saves_a_reviewable_real_ledger(tmp_path,monkeypatch):
    m=importlib.import_module('core.quant.research.strategy_one_d44')
    from core.quant.research.strategy_one_d23 import strategy_for_d23_variant
    days,b,raw,models=fixture()
    days=list(pd.bdate_range(days[0],periods=30).date)
    b=pd.concat([b.iloc[[0]]]*30,ignore_index=True)
    b['trade_date']=days;b['ordinal']=range(30)
    signals=pd.DataFrame(dict(ts_code=['A'],trade_date=[days[0]],entry_hit=[True],rank_score=[1.]))
    prepared=(strategy_for_d23_variant('recent_cohort_any_loss_cap5'),b,signals,None,set(),CorporateActionBook(),
        pd.Series(100.,index=pd.to_datetime(days)),days,{})
    monkeypatch.setattr(m,'OUTPUT',tmp_path)
    result=m.run_account('d23','risk25',prepared,models,'test')
    assert result['closed_event_count']==1 and result['trim_filled_orders']==1
    assert m.verify_completed(tmp_path/'d23_risk25','test')


def test_independent_ledger_rejects_changed_equity():
    m=importlib.import_module('core.quant.research.startup_risk_policy_review')
    days,b,raw,models=fixture()
    _,overlay,_,result=run_fixture()
    fills=pd.DataFrame([asdict(f) for f in result.fills])
    actions=pd.DataFrame(columns=['ts_code','effective_date','cash_amount','stock_shares'])
    samples=pd.DataFrame(overlay.samples)
    assert m.validate_ledger(fills,actions,samples,result.equity_curve,b,CostModel(),models)['states']==2
    changed=result.equity_curve.copy();changed.loc[2,'equity']+=1
    with pytest.raises(ValueError,match='equity'):
        m.validate_ledger(fills,actions,samples,changed,b,CostModel(),models)


def test_volatility_reference_uses_only_prior_observed_returns():
    m=importlib.import_module('core.quant.research.startup_risk_policy_review')
    market=np.tile([.01,-.01],50)
    frame=pd.DataFrame(dict(trade_date=pd.bdate_range('2021-01-01',periods=100),
        market_return=market,portfolio_return=market*.5))
    reference=m.volatility_reference(frame)
    assert reference.iloc[70].reference_weight==pytest.approx(.5)
    changed=frame.copy();changed.loc[80:,'portfolio_return']=.5
    again=m.volatility_reference(changed)
    pd.testing.assert_series_equal(reference.reference_weight.iloc[:81],again.reference_weight.iloc[:81])
