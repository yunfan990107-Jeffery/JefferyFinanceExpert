import importlib
import numpy as np
import pandas as pd


def module():return importlib.import_module('core.quant.research.expanded_continuation')


def test_tied_scores_do_not_create_fake_high_low_groups():
    m=module()
    frame=pd.DataFrame(dict(trade_date=['2021-01-01']*20,age=[3]*20,mean_prediction=1.,target=np.arange(20.)))
    assert m.daily_spreads(frame).empty


def test_spreads_compare_same_day_same_holding_age():
    m=module()
    frame=pd.DataFrame(dict(trade_date=['2021-01-01']*20,age=[3]*10+[5]*10,
        mean_prediction=list(range(10))*2,target=list(range(10))+list(np.arange(10.)+100)))
    result=m.daily_spreads(frame)
    assert len(result)==1 and result.iloc[0].spread==8.
    assert result.iloc[0].age_groups==2


def test_prediction_gate_rejects_recent_only_or_uncertain_improvement():
    m=module()
    quality=pd.DataFrame({'year':range(2021,2027),'risk_brier':[.2]*6,'prior_brier':[.25]*6})
    intervals=pd.DataFrame({'period':['full','2021-2024','2025-2026'],
        'estimate':[.02,.01,.03],'lower':[.01,.001,.001],'holm_p':[.01,.02,.03],'observed_dates':[200,150,120]})
    assert m.prediction_gate(quality,intervals)['passed']
    intervals.loc[0,'lower']=-.01
    assert not m.prediction_gate(quality,intervals)['passed']
    intervals.loc[0,'lower']=.01;intervals.loc[1,'estimate']=-.01
    assert not m.prediction_gate(quality,intervals)['passed']


def test_prediction_gate_handles_unavailable_inference_as_failure():
    m=module()
    quality=pd.DataFrame({'risk_brier':[.2]*6,'prior_brier':[.25]*6})
    intervals=pd.DataFrame({'period':['full','2021-2024','2025-2026'],
        'estimate':[None]*3,'lower':[None]*3,'holm_p':[None]*3,'observed_dates':[0]*3})
    assert not m.prediction_gate(quality,intervals)['passed']


def test_panel_requires_six_complete_paths_and_excludes_quarantine():
    m=module()
    from core.quant.research.expanded_exit_paths import SCENARIOS
    from core.quant.research.conditional_continuation import EXTRA
    rows=[dict(episode_id='e',ts_code='A',entry_date='2020-01-01',scenario=s,status='complete',
        maturity_date='2020-06-01',economic_return_pct=7. if s=='risk7_h40' else 2.,
        source_parity=True,age_at_request=40,exit_reason='max_holding') for s in SCENARIOS]
    days=list(pd.bdate_range('2020-01-01',periods=50).date)
    bars=pd.DataFrame(dict(ts_code=['A']*50,trade_date=days,ordinal=range(50),open=100.,close=100.,
        continuous_close=100.,ma5=100.,ma20=100.,low_volatility=-.02,momentum_change=0.))
    for col in EXTRA:bars[col]=.5
    paths=pd.DataFrame(rows)
    result=m.build_panel(paths,bars)
    assert len(result)==4 and np.allclose(result.target,.05)
    paths.loc[0,'source_parity']=False
    assert m.build_panel(paths,bars).empty
    paths=pd.DataFrame(rows);paths.loc[0,'status']='censored'
    assert m.build_panel(paths,bars).empty
