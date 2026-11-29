from datetime import date
import importlib
import numpy as np
import pandas as pd


def module():
    return importlib.import_module('core.quant.research.conditional_continuation')


def test_policy_prespecified_checkpoints_and_risk_target():
    m=module()
    assert m.continuation_decision(3,-.02,.7,True)=='continuation_early'
    assert m.continuation_decision(3,-.02,.2,True) is None
    assert m.continuation_decision(3,-.02,.2,False)=='continuation_early'
    assert m.continuation_decision(20,.02,.7,True)=='continuation_rejected'
    assert m.continuation_decision(20,.02,.2,True) is None
    assert m.continuation_decision(20,np.nan,np.nan,False)=='continuation_rejected'
    assert m.continuation_decision(7,-1.,1.,False) is None


def test_training_purges_whole_episode_at_strict_cutoff():
    m=module()
    p=pd.DataFrame(dict(episode_id=['a','b'],trade_date=['2020-01-01']*2,
        maturity_date=['2021-01-01','2020-12-31'],target=[.1,.2]))
    for feature in m.FEATURES:p[feature]=0.
    assert list(m.training_sample(p,date(2021,1,1)).episode_id)==['b']


def test_source_target_audit_rejects_changed_labels():
    import pytest
    from core.quant.research.continuation_review import validate_targets
    paths=pd.DataFrame([dict(episode_id='e',scenario=s,status='complete',maturity_date='2020-06-01',
        age_at_request=40,exit_reason='max_holding',economic_return_pct=v) for s,v in [('risk7_h40',7.),('pure_h3',2.)]])
    panel=pd.DataFrame([dict(episode_id='e',age=3,target=.05,maturity_date='2020-06-01')])
    assert validate_targets(panel,paths)==1
    panel.loc[0,'target']=.06
    with pytest.raises(ValueError,match='cashflow target mismatch'):validate_targets(panel,paths)


def test_risk_quality_compares_against_constant_training_prior():
    from core.quant.research.continuation_review import quality_metrics
    result=quality_metrics(np.array([-.1,.1]),np.array([0.,0.]),np.array([.5,.5]),np.ones(2),.5)
    assert result['risk_brier']==.25 and result['prior_brier']==.25
    assert result['mean_absolute_error']==.1


def test_extra_features_cannot_see_future_prices_or_volumes():
    m=module()
    days=list(pd.bdate_range('2020-01-01',periods=30).date)
    b=pd.DataFrame(dict(ts_code=['A']*30,trade_date=days,continuous_close=np.arange(100.,130.),
        continuous_high=np.arange(102.,132.),continuous_low=np.arange(98.,128.),
        open=np.arange(100.,130.),close=np.arange(100.,130.),volume_shares=np.arange(1000.,1030.)))
    market=pd.DataFrame(dict(trade_date=days,above_ma60_ratio=np.linspace(.2,.6,30)))
    a=m.extra_features(b,market)
    changed=b.copy();changed.loc[25:,'continuous_close']=999.;changed.loc[25:,'volume_shares']=999999.
    c=m.extra_features(changed,market)
    pd.testing.assert_frame_equal(a.iloc[:25],c.iloc[:25])


def test_targets_are_executable_cashflow_differences_not_prices():
    m=module()
    rows=[]
    for scenario in ['pure_h3','pure_h5','pure_h10','pure_h20','pure_h40','pure_h60',
                     'risk7_h3','risk7_h5','risk7_h10','risk7_h20','risk7_h40','risk7_h60']:
        rows.append(dict(episode_id='e',scenario=scenario,status='complete',maturity_date='2020-06-01',
            entry_date='2020-01-01',ts_code='A',economic_return_pct=7. if scenario=='risk7_h40' else 2.,
            age_at_request=40 if scenario=='risk7_h40' else 3,exit_reason='max_holding'))
    days=list(pd.bdate_range('2020-01-01',periods=40).date)
    b=pd.DataFrame(dict(ts_code=['A']*40,trade_date=days,ordinal=range(40),open=100.,close=100.,
        continuous_close=100.,ma5=100.,ma20=100.,low_volatility=-.02,momentum_change=0.))
    for feature in m.EXTRA:b[feature]=.5
    p=m.build_continuation_panel(pd.DataFrame(rows),b)
    assert len(p)==4 and np.allclose(p.target,.05)
    assert p.maturity_date.eq('2020-06-01').all()
    rows[10]['exit_reason']='stop_loss';rows[10]['age_at_request']=4
    p=m.build_continuation_panel(pd.DataFrame(rows),b)
    assert list(p.age)==[3]


def test_constant_model_has_finite_predictions_without_clipping_profit_tail():
    m=module()
    x=np.zeros((120,len(m.FEATURES)));y=np.full(120,2.)
    model=m.fit_pair(x,y,np.ones(120),'ridge')
    mean,risk=m.predict_pair(model,x[:1])
    assert mean[0]==2. and risk[0]==0.


def real_rules(mean=.02,risk=.1):
    m=module()
    from core.quant.research.strategy_one_d23 import strategy_for_d23_variant
    from core.quant.research.strategy_one_d33_rank import HIT_COLUMN,SCORE_COLUMN,FIXED_EXIT_PARAMS
    from core.quant.engine.portfolio import Position
    days=list(pd.bdate_range('2021-01-04',periods=45).date)
    b=pd.DataFrame(dict(ts_code=['A']*45,trade_date=days,ordinal=range(45),
        open=100.,high=106.,low=99.,close=105.,continuous_close=105.,ma5=104.,ma20=102.,
        low_volatility=-.02,momentum_change=.01,is_st_approx=False,volume_shares=100000,
        up_limit=200.,down_limit=1.,is_suspended=False,is_tradable=True,is_entry_eligible=True))
    for feature in m.EXTRA:b[feature]=.5
    f=pd.DataFrame({'ts_code':['A'],'trade_date':[days[0]],HIT_COLUMN:[True],SCORE_COLUMN:[1.]})
    models={2021:{'tree':dict(family='tree',mean={'value':mean},risk={'value':risk})}}
    rules=m.ConditionalContinuationRules(strategy_for_d23_variant('recent_cohort_any_loss_cap5'),f,b,
        params=FIXED_EXIT_PARAMS,models=models,mode='tree_joint')
    position=Position(shares=1000,cost_amount=100000,last_buy_date=days[0])
    return rules,b,position


def test_real_entry_anchor_recovered_at_third_day_and_max40_retained():
    rules,b,p=real_rules()
    assert rules.should_exit('A',b.trade_date.iloc[2],p,b.iloc[2]) is None
    assert rules.samples[0]['age']==3 and rules.states['A']['ordinal']==0
    assert rules.samples[0]['current_return']==.05 or abs(rules.samples[0]['current_return']-.05)<1e-12
    assert rules.should_exit('A',b.trade_date.iloc[19],p,b.iloc[19]) is None
    assert rules.should_exit('A',b.trade_date.iloc[39],p,b.iloc[39])=='max_holding'


def test_original_stop_precedes_positive_continuation_model():
    rules,b,p=real_rules()
    row=b.iloc[2].copy();row['close']=90.
    assert rules.should_exit('A',row.trade_date,p,row)=='stop_loss'
    assert not rules.samples


def test_actual_engine_early_signal_fills_next_open_without_buy_day_exit():
    from core.quant.engine.backtest import BacktestEngine
    from core.quant.engine.costs import CostModel
    from core.quant.contracts import OrderRequest,OrderSide
    rules,b,p=real_rules(mean=-.02,risk=.7)
    b['close']=100.;b['continuous_close']=100.
    rules._bars_by_code['A']=b.copy()
    class Provider:
        def __call__(self,day,portfolio,market):
            if day==b.trade_date.iloc[0]:
                return [OrderRequest('buy','A',OrderSide.BUY,day,day,1000)]
            position=portfolio.positions.get('A')
            if position is None or position.shares<=0 or position.locked_shares:return []
            action=rules.should_exit('A',day,position,market.bar(day,'A'))
            return [OrderRequest('sell','A',OrderSide.SELL,day,day,position.shares,persistent=True,reason=action.reason)] if action else []
    result=BacktestEngine(b,1e6,CostModel()).run(Provider())
    assert result.fills[0].trade_date==b.trade_date.iloc[1]
    assert result.fills[1].trade_date==b.trade_date.iloc[4]
    assert rules.samples[0]['age']==3
