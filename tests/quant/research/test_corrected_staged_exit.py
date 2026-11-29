from datetime import date
import importlib
import pandas as pd


def rules(mode, forward=.01, remaining=-.5):
    m=importlib.import_module('core.quant.research.corrected_staged_exit')
    from core.quant.research.strategy_one_d23 import strategy_for_d23_variant
    from core.quant.research.strategy_one_d33_rank import HIT_COLUMN,SCORE_COLUMN,FIXED_EXIT_PARAMS
    dates=pd.bdate_range('2021-01-04',periods=40).date
    bars=pd.DataFrame(dict(ts_code=['A']*40,trade_date=dates,ordinal=range(40),
        open=[100.]*40,close=[105.]*40,continuous_close=[105.]*40,
        ma5=[99.]*40,ma20=[100.]*40,low_volatility=[-.02]*40,momentum_change=[.01]*40,
        is_st_approx=[False]*40))
    signals=pd.DataFrame({'ts_code':['A'],'trade_date':[dates[0]],HIT_COLUMN:[True],SCORE_COLUMN:[1.]})
    model=dict(remaining={2021:{'value':remaining}},forward={2021:{'value':forward}})
    return m.CorrectedStagedExitRules(strategy_for_d23_variant('recent_cohort_any_loss_cap5'),
        signals,bars,params=FIXED_EXIT_PARAMS,models=model,mode=mode),bars


def test_plain_extension_not_accidentally_forced_to_pass_trend_gate():
    from core.quant.engine.portfolio import Position
    r,b=rules('aligned_extend')
    p=Position(shares=100,cost_amount=10000,last_buy_date=b.trade_date.iloc[0])
    assert r.should_exit('A',b.trade_date.iloc[19],p,b.iloc[19]) is None
    r,b=rules('aligned_extend_trend')
    assert r.should_exit('A',b.trade_date.iloc[19],p,b.iloc[19]).reason=='extension_rejected'


def test_combined_after_twenty_ignores_remaining_model_and_keeps_safety_cap():
    from core.quant.engine.portfolio import Position
    r,b=rules('aligned_combined');b['ma5']=101.
    r._bars_by_code['A']['ma5']=101.
    p=Position(shares=100,cost_amount=10000,last_buy_date=b.trade_date.iloc[0])
    assert r.should_exit('A',b.trade_date.iloc[24],p,b.iloc[24]) is None
    assert r.states['A']['ordinal']==0 and r.samples[0]['age']==25
    assert r.should_exit('A',b.trade_date.iloc[39],p,b.iloc[39])=='max_holding'
