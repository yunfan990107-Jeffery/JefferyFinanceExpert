"""D50 actual-account tests for bounded multi-stage additions and reductions."""
from dataclasses import asdict, replace
import importlib
import numpy as np
import pandas as pd
import pytest
from core.quant.engine.costs import CostModel
from core.quant.contracts import OrderSide
from core.quant.research import strategy_one_d33_rank as r
from core.quant.research.budgeted_add import AnchoredExitRules
from core.quant.research.strategy_one_d23 import strategy_for_d23_variant


def module():
    return importlib.import_module('core.quant.research.scaling_catalog')


def fixture(mode, prices=None, mutate=None, costs=None, actions=None):
    m = module()
    days = list(pd.bdate_range('2021-01-04', periods=30).date)
    prices = np.asarray(prices if prices is not None else [10+i*.03 for i in range(30)])
    bars = pd.DataFrame(dict(ts_code='A', trade_date=days, ordinal=range(30), open=prices,
        high=prices+.1, low=prices-.1, close=prices, continuous_close=prices,
        volume_shares=1e7, up_limit=100., down_limit=1., is_suspended=False,
        is_tradable=True, is_entry_eligible=True, is_st_approx=False,
        ma5=prices-.02, ma20=prices-.03, atr14=.1, below_ma20_2=False,
        prior_close10_high=9., ma_cross=False))
    if mutate:
        mutate(bars)
    spec = strategy_for_d23_variant('recent_cohort_any_loss_cap5')
    frame = pd.DataFrame(dict(ts_code=['A'],trade_date=[days[0]],**{r.HIT_COLUMN:[True],r.SCORE_COLUMN:[1.]}))
    costs = costs or CostModel(slippage_rate=.001)
    states = {}
    raw = r._SignalExecutor(spec,frame,AnchoredExitRules(spec,frame,bars,params=r.FIXED_EXIT_PARAMS,states=states),costs)
    overlay = m.ScalingCatalog(raw,raw=raw,states=states,mode=mode,strong_dates=set(),costs=costs)
    engine = m.ScalingEngine(bars,1e6,costs,cancelled=set(),corporate_actions=actions,observer=overlay)
    r._reset_order_counter()
    result = engine.run(overlay)
    return days,bars,overlay,engine,result


def test_catalog_has_twelve_families_and_three_controls():
    assert len(module().POLICIES) == 12
    assert set(module().CONTROLS) == {'original10','half5','quarter25'}


@pytest.mark.parametrize('mode',['time_equal','time_front','time_back'])
def test_three_tranches_use_original_holding_clock(mode):
    days,_,overlay,engine,result = fixture(mode)
    buys = [x for x in result.fills if x.side == OrderSide.BUY]
    assert len(buys) == 3
    assert [x.trade_date for x in buys] == [days[1],days[4],days[7]]
    assert result.fills[-1].trade_date == days[21]
    assert result.fills[-1].reason == 'max_holding'
    assert len(overlay.requests) == 2
    assert min(x['cash_after'] for x in engine.attempts) >= 0


def test_fixed_days_do_not_average_down_after_original_stop():
    prices = [10.,10.,9.,8.5]+[8.5]*26
    days,_,overlay,_,result = fixture('time_front',prices)
    assert sum(x.side == OrderSide.BUY for x in result.fills) == 1
    assert result.fills[-1].reason == 'stop_loss'
    assert not overlay.requests


def test_add_partial_fill_is_one_attempt_not_retried_and_gap_can_reject():
    def limit(bars):
        bars.loc[4,'volume_shares'] = 1000.
    _,_,overlay,engine,result = fixture('time_front',mutate=limit)
    adds = [x for x in result.fills if str(x.reason).startswith('d50_add')]
    assert len(adds) == 2 and adds[0].quantity == 100
    first = overlay.requests[0]['order_id']
    assert sum(x['order_id']==first for x in engine.attempts) == 1


def test_atr_pyramid_max_four_units_and_original_exit_not_reset():
    days,_,overlay,_,result = fixture('atr_pyramid',prices=[10+i*.2 for i in range(30)])
    assert sum(x.side == OrderSide.BUY for x in result.fills) == 4
    assert len(overlay.requests) == 3
    assert result.fills[-1].trade_date == days[21]


def test_profit_ladder_has_two_partial_exits_and_no_later_adds():
    _,_,overlay,_,result = fixture('profit_ladder',prices=[10+i*.16 for i in range(30)])
    trims = [x for x in result.fills if str(x.reason).startswith('d50_trim')]
    assert len(trims) == 2
    assert all(not x['persistent'] for x in overlay.requests if x['side']=='sell')
    assert sum(x.side == OrderSide.BUY for x in result.fills) == 2


def test_original_stop_checked_even_on_add_fill_day():
    def crash(bars):
        bars.loc[4,['close','continuous_close']] = 8.
    days,_,_,_,result = fixture('time_front',mutate=crash)
    assert result.fills[-1].trade_date == days[5]
    assert result.fills[-1].reason == 'stop_loss'


def test_chandelier_reduces_once_never_readds():
    prices = [10,10.03,10.5,10.6,10.1]+[10.1]*25
    _,_,overlay,_,result = fixture('chandelier',prices)
    assert sum(str(x.reason).startswith('d50_trim') for x in result.fills) == 1
    assert sum(x.side == OrderSide.BUY for x in result.fills) == 2
    assert len([x for x in overlay.requests if x['side']=='sell']) == 1


def test_signal_high_excludes_current_and_future():
    m=module()
    bars = pd.DataFrame(dict(ts_code='A',trade_date=pd.bdate_range('2021-01-04',periods=15).date,
        continuous_close=np.arange(15.)+10))
    enriched=m.enrich_quotes(bars)
    assert np.isnan(enriched.iloc[9].prior_close10_high)
    assert enriched.iloc[10].prior_close10_high == 19
    changed=bars.copy();changed.loc[11:,'continuous_close']=1e8
    assert m.enrich_quotes(changed).iloc[10].prior_close10_high == 19


@pytest.mark.parametrize('mode', ['half5','quarter25','vol_target','trend_restore','portfolio_taper','r_pyramid','breakout','pullback'])
def test_every_policy_runs_real_unlevered_orders(mode):
    _,_,overlay,engine,result=fixture(mode)
    assert result.fills and result.fills[-1].side==OrderSide.SELL
    assert all(x.quantity%100==0 for x in result.fills if x.side==OrderSide.BUY)
    assert result.equity_curve.cash.min()>=0
    assert all(x['cumulative_buy_cost']<=.15*x['signal_nav']+1e-6 for x in overlay.samples)


def test_independent_multiple_buy_partial_sell_ledger_detects_tampering():
    review=importlib.import_module('core.quant.research.scaling_catalog_review')
    _,bars,overlay,_,result=fixture('profit_ladder',prices=[10+i*.16 for i in range(30)])
    fills=pd.DataFrame([asdict(x) for x in result.fills])
    trades=pd.DataFrame(r.closed_episode_rows(result.fills,result.corporate_actions))
    args=[fills,pd.DataFrame(columns=['ts_code','effective_date','cash_amount','stock_shares']),
        pd.DataFrame(overlay.samples),result.equity_curve,bars,CostModel(slippage_rate=.001),trades]
    checked=review.validate_ledger(*args)
    assert checked['fills']==len(fills) and checked['independently_closed_episodes']==1
    bad=fills.copy();bad.loc[0,'quantity']+=100
    with pytest.raises(ValueError):
        review.validate_ledger(bad,*args[1:])


def test_two_day_trend_cut_then_single_bounded_restore():
    def trend(bars):
        bars.loc[8:9,'ma20']=20.
    _,_,overlay,_,result=fixture('trend_restore',mutate=trend)
    reasons=[x.reason for x in result.fills]
    assert sum('trend_cut' in x for x in reasons)==1
    assert sum(x.endswith('_restore') and 'add' in x for x in reasons)==1
    assert all(x['age']<=20 for x in overlay.samples)


def test_trim_reject_is_not_retried_or_assumed_filled():
    def halt(bars):
        bars.loc[7,'is_suspended']=True
    _,_,overlay,engine,result=fixture('profit_ladder',prices=[10+i*.16 for i in range(30)],mutate=halt)
    # First 1R request occurs at index6, next open at index7 is halted.
    request=next(x for x in overlay.requests if x['stage']=='profit1')
    attempts=[x for x in engine.attempts if x['order_id']==request['order_id']]
    assert len(attempts)==1 and attempts[0]['filled_quantity']==0
    assert all(x.order_id!=request['order_id'] for x in result.fills)


def test_stock_rights_cash_receivable_and_multiple_actions_keep_cost_basis():
    from core.quant.engine.corporate_actions import CorporateActionBook
    days=list(pd.bdate_range('2021-01-04',periods=30).date)
    actions=CorporateActionBook(pd.DataFrame([dict(ts_code='A',record_date=days[5],ex_date=days[6],
        pay_date=days[15],div_listdate=days[25],cash_div=.1,stk_div=.5)]))
    def ex(bars):
        bars.loc[6:,['open','close']]/=1.5
    _,bars,overlay,engine,result=fixture('profit_ladder',prices=[10+i*.16 for i in range(30)],mutate=ex,actions=actions)
    review=importlib.import_module('core.quant.research.scaling_catalog_review')
    checked=review.validate_ledger(pd.DataFrame([asdict(x) for x in result.fills]),
        pd.DataFrame([asdict(x) for x in result.corporate_actions]),pd.DataFrame(overlay.samples),
        result.equity_curve,bars,CostModel(slippage_rate=.001))
    assert checked['fills']==len(result.fills)
    assert engine.cost_repairs


def test_future_quotes_do_not_change_already_issued_actions():
    days,_,a,_,_=fixture('time_front')
    def later(bars):
        bars.loc[10:,['open','close','continuous_close','ma5','ma20']]=100.
    _,_,b,_,_=fixture('time_front',mutate=later)
    assert [x for x in a.requests if x['trade_date']<=days[8]]==[x for x in b.requests if x['trade_date']<=days[8]]


def test_runner_archive_and_resume_are_linked_to_source_identity(tmp_path,monkeypatch):
    runner=importlib.import_module('core.quant.research.strategy_one_d50')
    from core.quant.engine.corporate_actions import CorporateActionBook
    days,bars,_,_,_=fixture('time_front')
    frame=pd.DataFrame(dict(ts_code=['A'],trade_date=[days[0]],entry_hit=[True],rank_score=[1.]))
    prepared=(strategy_for_d23_variant('recent_cohort_any_loss_cap5'),bars,frame,None,set(),
        CorporateActionBook(),pd.Series(100.,index=pd.to_datetime(days)),days,{})
    monkeypatch.setattr(runner,'OUTPUT',tmp_path)
    runner.run_account('time_front',10,prepared,'test')
    assert runner.verify_completed(tmp_path/'time_front_slip10','test')
    assert (tmp_path/'time_front_slip10/attempts.csv').exists()
    assert len(pd.read_csv(tmp_path/'time_front_slip10/requests.csv'))==2


def test_independent_action_budget_rejects_extra_lots_or_future_peak():
    review=importlib.import_module('core.quant.research.scaling_catalog_review')
    _,bars,overlay,engine,result=fixture('time_front')
    samples=pd.DataFrame(overlay.samples);requests=pd.DataFrame(overlay.requests)
    args=[samples,requests,pd.DataFrame(overlay.initial_orders),pd.DataFrame([asdict(x) for x in result.orders]),
        pd.DataFrame(engine.attempts),result.equity_curve,bars,CostModel(slippage_rate=.001),'time_front',set()]
    assert review.validate_actions(*args)['requests']==2
    bad=requests.copy();bad.loc[0,'quantity']+=100
    with pytest.raises(ValueError):
        review.validate_actions(samples,bad,*args[2:])
    bad=samples.copy();bad.loc[0,'peak']+=100
    with pytest.raises(ValueError,match='peak'):
        review.validate_ledger(pd.DataFrame([asdict(x) for x in result.fills]),
            pd.DataFrame(columns=['ts_code','effective_date','cash_amount','stock_shares']),bad,result.equity_curve,
            bars,CostModel(slippage_rate=.001))


@pytest.mark.parametrize('mode',['time_equal','time_back','atr_pyramid','r_pyramid','breakout',
    'pullback','vol_target','profit_ladder','chandelier','trend_restore','portfolio_taper','half5','quarter25'])
def test_independent_stage_audit_for_all_registered_families(mode):
    review=importlib.import_module('core.quant.research.scaling_catalog_review')
    _,bars,overlay,engine,result=fixture(mode,prices=[10+i*.16 for i in range(30)])
    requests=pd.DataFrame(overlay.requests,columns=list(overlay.samples[0])+['order_id','persistent'])
    check=review.validate_actions(pd.DataFrame(overlay.samples),requests,pd.DataFrame(overlay.initial_orders),
        pd.DataFrame([asdict(x) for x in result.orders]),pd.DataFrame(engine.attempts),result.equity_curve,
        bars,CostModel(slippage_rate=.001),mode,set())
    assert check['requests']==len(requests)


def test_opening_gap_is_reported_not_capped_with_future_information():
    review=importlib.import_module('core.quant.research.scaling_catalog_review')
    def gap(bars):
        bars.loc[4,'open']=15.
    _,bars,overlay,_,result=fixture('time_front',mutate=gap)
    rows=review.opening_diagnostics(pd.DataFrame(overlay.samples),pd.DataFrame(overlay.requests),
        pd.DataFrame([asdict(x) for x in result.fills]),result.equity_curve,bars)
    assert rows.iloc[0].open_gap>.4
    assert rows.iloc[0].actual_buy_cost>rows.iloc[0].max_signal_notional


def test_independent_background_metrics_handle_seed_in_same_year():
    review=importlib.import_module('core.quant.research.scaling_catalog_review')
    curve=pd.DataFrame(dict(trade_date=['2016-01-03','2016-01-04','2016-01-05'],equity=[100.,90.,99.]))
    values=review.independent_period(curve,2016,2016)
    assert values['return_days']==2
    assert values['total_return']==pytest.approx(-.01)
    assert values['max_drawdown']==pytest.approx(.10)


def test_pullback_needs_actual_dip_and_fresh_ma5_reclaim():
    def dip(bars):
        bars.loc[3,'ma5']=10.85
    days,_,overlay,_,result=fixture('pullback',prices=[10,10.03,11,10.8,10.9]+[10.9]*25,mutate=dip)
    assert [x.trade_date for x in result.fills if str(x.reason).startswith('d50_add_')]==[days[5]]
    assert len(overlay.requests)==1 and overlay.requests[0]['pullback_seen']


def test_volatility_target_can_trim_and_readd_without_restarting_clock():
    def volatility(bars):
        bars.loc[6:8,'atr14']=1.
    days,_,overlay,_,result=fixture('vol_target',mutate=volatility)
    assert sum(str(x.reason).startswith('d50_trim_') for x in result.fills)>=1
    assert sum(str(x.reason).startswith('d50_add_') for x in result.fills)>=2
    assert result.fills[-1].trade_date==days[21]
    assert max(x['cumulative_buy_cost']/x['signal_nav'] for x in overlay.samples)<=.15


def test_portfolio_drawdown_cut_is_real_once_and_blocks_later_time_add():
    _,_,overlay,_,result=fixture('portfolio_taper',prices=[10,10,35,20,20]+[20]*25)
    assert sum(str(x.reason).startswith('d50_trim_') for x in result.fills)==1
    assert sum(x.side==OrderSide.BUY for x in result.fills)==1
    assert len([x for x in overlay.requests if x['stage']=='taper'])==1
