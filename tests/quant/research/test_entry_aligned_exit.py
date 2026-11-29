from datetime import date
import importlib
import numpy as np
import pandas as pd
import pytest


def module():
    return importlib.import_module('core.quant.research.entry_aligned_exit')


def history():
    return pd.DataFrame(dict(trade_date=[date(2021,1,d) for d in (4,5,6)],
        ordinal=[10,11,12],open=[100.,99.,102.],close=[100.,101.,200.],
        continuous_close=[100.,101.,200.]))


def test_t_plus_one_first_observation_uses_actual_entry_anchor_and_age():
    m=module();states={}
    m.seed_episode(states,'x',date(2021,1,4),date(2021,1,5),history())
    v=m.observe(states,'x',date(2021,1,4),11,101.,99.)
    assert v['age']==2 and np.isclose(v['current_return'],.01)
    assert states['x']['anchor']==100. and states['x']['peak']==101.


def test_seed_excludes_future_and_reentry_resets_state():
    m=module();states={}
    m.seed_episode(states,'x',date(2021,1,4),date(2021,1,5),history())
    assert states['x']['peak']==101.
    m.seed_episode(states,'x',date(2021,1,6),date(2021,1,6),history())
    assert states['x']['anchor']==102. and states['x']['ordinal']==12


def test_seed_reconstructs_adjusted_open_and_retains_entry_close_peak():
    m=module();h=history();h.loc[0,'continuous_close']=110.;states={}
    m.seed_episode(states,'x',date(2021,1,4),date(2021,1,5),h)
    v=m.observe(states,'x',date(2021,1,4),11,101.,99.)
    assert states['x']['anchor']==110. and states['x']['peak']==110.
    assert v['drawdown']==pytest.approx(101/110-1)


def test_missing_entry_bar_fails_instead_of_silently_using_next_day():
    with pytest.raises(ValueError,match='entry'):
        module().seed_episode({},'x',date(2021,1,3),date(2021,1,5),history())


def test_pending_partial_sale_gap_does_not_lose_intervening_close_peak():
    m=module();h=history();states={}
    h.loc[1,'continuous_close']=150.
    m.seed_episode(states,'x',date(2021,1,4),date(2021,1,4),h)
    # Simulate an unobserved session while an exit order is pending.
    h.loc[2,'continuous_close']=110.
    m.advance_peak(states['x'],h,12)
    v=m.observe(states,'x',date(2021,1,4),12,110.,100.)
    assert v['peak_return']==.5 and v['drawdown']==pytest.approx(110/150-1)


def values(**changes):
    return dict(age=3,current_return=-.01,peak_return=.01,drawdown=-.02,
        distance5=-.01,distance20=-.02,volatility=.02,momentum=-.01,**changes)


def test_early_model_needs_confirmation_for_confirmed_mode():
    m=module();v=values();v['current_return']=.01
    assert m.decide('model_start',v,-.02,False).reason=='startup_model'
    assert m.decide('confirmed_start',v,-.02,False) is None
    v['current_return']=-.01
    assert m.decide('confirmed_start',v,-.02,False).reason=='startup_confirmed'
    v['age']=5
    assert m.decide('confirmed_start',v,-.02,False) is None


def test_persistent_failure_does_not_cut_already_strong_start():
    m=module();v=values();v['age']=6
    assert m.decide('persistent_failure',v,np.nan,False).reason=='startup_stalled'
    v['peak_return']=.08
    assert m.decide('persistent_failure',v,np.nan,False) is None


def test_profit_protection_half_is_one_time_and_not_early_weakness():
    m=module();v=values();v.update(age=9,peak_return=.15,current_return=.08,drawdown=-.061)
    action=m.decide('profit_half',v,np.nan,False)
    assert action.reason=='profit_half' and action.fraction==.5
    assert m.decide('profit_half',v,np.nan,True) is None
    assert m.decide('profit_full',v,np.nan,False).fraction==1.
    v['momentum']=.01
    assert m.decide('profit_half',v,np.nan,False) is None


def test_combined_keeps_distinct_start_and_profit_phases():
    m=module();v=values()
    assert m.decide('combined',v,-.02,False).reason=='startup_confirmed'
    v.update(age=10,peak_return=.1,current_return=.03,drawdown=-.07)
    assert m.decide('combined',v,-.02,False).fraction==.5


@pytest.mark.parametrize('mode', ['model_start', 'profit_half'])
def test_actual_engine_t_plus_one_alignment_and_one_time_partial_exit(mode):
    from core.quant.engine.backtest import BacktestEngine
    from core.quant.engine.costs import CostModel
    from core.quant.contracts import OrderSide
    from core.quant.service import _SignalExecutor
    from core.quant.research.cash_breadth_reversal_backtest import HIT_COLUMN, SCORE_COLUMN
    from core.quant.research.strategy_one_d23 import strategy_for_d23_variant
    from core.quant.research.strategy_one_d33_rank import FIXED_EXIT_PARAMS

    days=pd.bdate_range('2021-01-04',periods=10).date
    close=[100.,110.,110.,112.,115.,108.,107.,108.,90.,89.]
    if mode=='model_start':close=[100.,100.,98.,97.,97.,97.,97.,97.,97.,97.]
    opens=[100.,100.,99.,110.,112.,115.,108.,107.,108.,89.]
    bars=pd.DataFrame(dict(ts_code=['A']*10,trade_date=days,open=opens,close=close,
        continuous_close=close,high=np.maximum(opens,close)+1,low=np.minimum(opens,close)-1,
        up_limit=[1000.]*10,down_limit=[1.]*10,volume_shares=[1000000.]*10,
        is_tradable=[True]*10,is_entry_eligible=[True]*10,is_st_approx=[False]*10,
        is_suspended=[False]*10,ordinal=range(10),ma5=[120.]*10,ma20=[100.]*10,
        low_volatility=[-.01]*10,momentum_change=[-.01]*10))
    signals=pd.DataFrame(dict(ts_code=['A'],trade_date=[days[0]],**{HIT_COLUMN:[True],SCORE_COLUMN:[1.]}))
    spec=strategy_for_d23_variant('recent_cohort_any_loss_cap5')
    models=dict(remaining={2021:{'value':-.02}},forward={},ridge={})
    rules=module().EntryAlignedExitRules(spec,signals,bars,params=FIXED_EXIT_PARAMS,models=models,mode=mode)
    costs=CostModel()
    result=BacktestEngine(bars,1e6,costs).run(_SignalExecutor(spec,signals,rules,costs))
    first=rules.samples[0]
    assert first['trade_date']==days[2] and first['age']==2 and first['anchor']==100.
    assert first['peak']==max(close[1:3])
    sells=[f for f in result.fills if f.side==OrderSide.SELL]
    buys=[f for f in result.fills if f.side==OrderSide.BUY]
    if mode=='model_start':
        assert len(sells)==1 and sells[0].trade_date==days[3]
    else:
        assert len(sells)==2 and sells[0].trade_date==days[6] and sells[1].trade_date==days[9]
        assert sells[0].quantity==(buys[0].quantity//2//100)*100
        assert len(rules.requests)==1 and rules.requests[0]['fraction']==.5
        assert sum(f.quantity for f in sells)==buys[0].quantity
