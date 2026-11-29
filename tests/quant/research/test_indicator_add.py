"""D51 causal indicator confirmation and real-account adapter tests."""
from dataclasses import asdict
import importlib
import numpy as np
import pandas as pd
import pytest
from core.quant.contracts import OrderSide


def module():
    return importlib.import_module('core.quant.research.indicator_add')


def history(prices):
    return pd.DataFrame(dict(ts_code='A',trade_date=pd.bdate_range('2020-01-02',periods=len(prices)).date,
        continuous_close=prices,volume_shares=1000.))


def test_ma_and_macd_are_fresh_crosses_not_persistent_bullish_states():
    prices=np.r_[np.linspace(20,10,130),np.linspace(10,20,25)]
    signals=module().build_features(history(prices))
    assert signals.ind_ma.sum()==1 and signals.ind_macd.sum()==1
    assert not signals.iloc[-1].ind_ma and not signals.iloc[-1].ind_macd


def test_volume_and_breakout_thresholds_exclude_current_and_future():
    bars=history(np.r_[np.full(130,10.),11.,12.])
    bars.loc[130,'volume_shares']=1500.
    result=module().build_features(bars)
    assert result.iloc[130].ind_volume20
    assert result.iloc[130].ind_prior20==10.
    assert result.iloc[130].ind_prior_volume5==1000.
    later=bars.copy();later.loc[131:,['continuous_close','volume_shares']]=1e8
    pd.testing.assert_frame_equal(module().build_features(later).iloc[:131],result.iloc[:131])


def test_feature_validation_rejects_duplicates_and_keeps_symbols_isolated():
    bars=history(np.r_[np.full(130,10.),11.])
    with pytest.raises(ValueError,match='duplicate'):
        module().build_features(pd.concat([bars,bars.iloc[:1]]))
    combined=module().build_features(pd.concat([bars,bars.assign(ts_code='B',continuous_close=100.)]))
    assert combined.loc[combined.ts_code.eq('B'),'ind_breakout20'].sum()==0
    assert not combined.loc[combined.ts_code.eq('A')].iloc[:119].ind_breakout20.any()


def fixture(policy,mutate=None):
    from core.quant.research import strategy_one_d33_rank as r
    from core.quant.research.strategy_one_d23 import strategy_for_d23_variant
    from core.quant.research.budgeted_add import AnchoredExitRules
    from core.quant.research.scaling_catalog import ScalingEngine
    from core.quant.engine.costs import CostModel
    days=list(pd.bdate_range('2021-01-04',periods=30).date)
    prices=10.+np.arange(30)*.03
    bars=pd.DataFrame(dict(ts_code='A',trade_date=days,ordinal=range(130,160),open=prices,
        high=prices+.1,low=prices-.1,close=prices,continuous_close=prices,volume_shares=1e6,
        up_limit=100.,down_limit=1.,is_suspended=False,is_tradable=True,is_entry_eligible=True,
        is_st_approx=False,ma5=prices-.02,ma20=prices-.03,atr14=.1,
        ind_ma=False,ind_macd=False,ind_ma_volume=False,ind_macd_volume=False,
        ind_breakout10=False,ind_breakout20=False,ind_volume20=False,
        ind_prior20=10.,ind_prior10=10.,ind_prior_volume5=2e6))
    key={'ma_cross':'ind_ma','macd_cross':'ind_macd','ma_volume':'ind_ma_volume','macd_volume':'ind_macd_volume',
        'breakout10':'ind_breakout10','breakout20':'ind_breakout20','volume20':'ind_volume20'}
    bars.loc[4,key.get(policy,'ind_breakout20')]=True
    if policy=='retest20':
        bars.loc[4,'volume_shares']=2e6
    if mutate:
        mutate(bars)
    spec=strategy_for_d23_variant('recent_cohort_any_loss_cap5')
    frame=pd.DataFrame(dict(ts_code=['A'],trade_date=[days[0]],**{r.HIT_COLUMN:[True],r.SCORE_COLUMN:[1.]}))
    costs=CostModel(slippage_rate=.001);states={}
    raw=r._SignalExecutor(spec,frame,AnchoredExitRules(spec,frame,bars,params=r.FIXED_EXIT_PARAMS,states=states),costs)
    provider=module().IndicatorAdd(raw,raw=raw,states=states,policy=policy,strong_dates=set(),costs=costs)
    engine=ScalingEngine(bars,1e6,costs,cancelled=set(),observer=provider)
    r._reset_order_counter();result=engine.run(provider)
    return days,bars,provider,engine,result


@pytest.mark.parametrize('policy',['ma_cross','macd_cross','ma_volume','macd_volume','breakout10','breakout20','volume20'])
def test_indicator_add_is_once_next_open_with_original_twenty_day_clock(policy):
    days,_,provider,_,result=fixture(policy)
    assert [x.trade_date for x in result.fills if x.side==OrderSide.BUY]==[days[1],days[5]]
    assert result.fills[-1].trade_date==days[21]
    assert len(provider.requests)==1


def test_retest_requires_earlier_breakout_and_cannot_retest_same_bar():
    days,_,provider,_,result=fixture('retest20')
    assert provider.requests[0]['trade_date']==days[5]
    assert [x.trade_date for x in result.fills if str(x.reason).startswith('d50_add')]==[days[6]]
    assert provider.confirmations[0]['setup_ordinal']==134


def test_retest_invalidates_on_failure_and_uses_fixed_old_resistance():
    def failed(bars):
        bars.loc[5,['close','continuous_close']]=9.99
    _,_,provider,_,_=fixture('retest20',failed)
    assert not provider.requests


def test_rejected_add_is_consumed_not_retried_on_next_signal():
    def halt(bars):
        bars.loc[5,'is_suspended']=True
        bars.loc[6,'ind_ma']=True
    _,_,provider,engine,result=fixture('ma_cross',halt)
    assert len(provider.requests)==1
    assert sum(x.side==OrderSide.BUY for x in result.fills)==1
    assert any(x['reject_reason']=='suspended' for x in engine.attempts)


def test_original_stop_wins_over_indicator_trigger():
    def stop(bars):
        bars.loc[4,['close','continuous_close']]=8.
    _,_,provider,_,result=fixture('ma_cross',stop)
    assert not provider.requests and result.fills[-1].reason=='stop_loss'


def test_runner_saves_linked_confirmations_and_reuses_identical_completed_account(tmp_path,monkeypatch):
    runner=importlib.import_module('core.quant.research.strategy_one_d51')
    from core.quant.engine.corporate_actions import CorporateActionBook
    from core.quant.research.strategy_one_d23 import strategy_for_d23_variant
    days,bars,_,_,_=fixture('ma_cross')
    signals=pd.DataFrame(dict(ts_code=['A'],trade_date=[days[0]],entry_hit=[True],rank_score=[1.]))
    prepared=(strategy_for_d23_variant('recent_cohort_any_loss_cap5'),bars,signals,None,set(),
        CorporateActionBook(),pd.Series(100.,index=pd.to_datetime(days)),days,{})
    monkeypatch.setattr(runner,'OUTPUT',tmp_path)
    runner.run_account('ma_cross',10,prepared,'test')
    assert runner.verify_completed(tmp_path/'ma_cross_slip10','test')
    assert len(pd.read_csv(tmp_path/'ma_cross_slip10/confirmations.csv'))==1


def test_independent_feature_review_detects_today_included_in_resistance():
    review=importlib.import_module('core.quant.research.indicator_add_review')
    source=history(np.r_[np.full(130,10.),11.,12.])
    features=module().build_features(source)
    assert review.validate_features(source,features)==len(features)
    bad=features.copy();bad.loc[130,'ind_prior20']=11.
    with pytest.raises(ValueError,match='feature'):
        review.validate_features(source,bad)


@pytest.mark.parametrize('policy',['ma_cross','retest20'])
def test_independent_indicator_budget_and_setup_replay(policy):
    review=importlib.import_module('core.quant.research.indicator_add_review')
    _,bars,provider,engine,result=fixture(policy)
    costs=engine.cost_model
    args=[pd.DataFrame(provider.samples),pd.DataFrame(provider.requests),pd.DataFrame(provider.confirmations),
        pd.DataFrame(provider.initial_orders),pd.DataFrame([asdict(x) for x in result.orders]),
        pd.DataFrame(engine.attempts),result.equity_curve,bars,costs,policy,set()]
    assert review.validate_indicator_actions(*args)['requests']==1
    bad=args[1].copy();bad.loc[0,'quantity']+=100
    with pytest.raises(ValueError):
        review.validate_indicator_actions(args[0],bad,*args[2:])


def test_first_entry_close_can_confirm_but_never_backdates_add_fill():
    def early(bars):
        bars.loc[1,'ind_ma']=True
        bars.loc[1,['close','continuous_close']]=10.08
    days,_,provider,_,result=fixture('ma_cross',early)
    assert provider.requests[0]['age']==1
    assert [x.trade_date for x in result.fills if x.side==OrderSide.BUY]==[days[1],days[2]]
    assert result.fills[-1].trade_date==days[21]


def test_signal_blocked_by_ma5_is_not_latched_for_later_days():
    def blocked(bars):
        bars.loc[4,'ma5']=bars.loc[4,'continuous_close']+1
    _,_,provider,_,_=fixture('ma_cross',blocked)
    assert len(provider.confirmations)==1 and not provider.requests


def test_partial_indicator_fill_is_not_another_add_opportunity():
    def limited(bars):
        bars.loc[5,'volume_shares']=1000.
        bars.loc[6,'ind_ma']=True
    _,_,provider,_,result=fixture('ma_cross',limited)
    additions=[x for x in result.fills if str(x.reason).startswith('d50_add_')]
    assert len(additions)==1 and additions[0].quantity==100
    assert len(provider.requests)==1


def test_retest_expires_after_five_days_without_touching_setup_level():
    def miss(bars):
        bars.loc[5:9,'low']=10.5
        bars.loc[10,'low']=9.99
    _,_,provider,_,_=fixture('retest20',miss)
    assert not provider.requests


def test_audit_csv_preserves_fractional_volume_setup_anchor(tmp_path):
    review=importlib.import_module('core.quant.research.indicator_add_review')
    original=112375440.99999999
    def fractional_volume(bars):
        bars.loc[4,'volume_shares']=original
    _,bars,provider,engine,result=fixture('retest20',fractional_volume)
    path=tmp_path/'confirmations.csv'
    pd.DataFrame(provider.confirmations).to_csv(path,index=False)
    # Default pandas parsing rounds this real-world volume up by 1.49e-8.
    assert pd.read_csv(path).iloc[0].setup_volume!=original
    confirmations=review.read_audit_csv(path)
    assert confirmations.iloc[0].setup_volume==original
    checked=review.validate_indicator_actions(pd.DataFrame(provider.samples),pd.DataFrame(provider.requests),
        confirmations,pd.DataFrame(provider.initial_orders),pd.DataFrame([asdict(x) for x in result.orders]),
        pd.DataFrame(engine.attempts),result.equity_curve,bars,engine.cost_model,'retest20',set())
    assert checked['requests']==1
