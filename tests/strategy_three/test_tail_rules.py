import importlib
import pandas as pd
import pytest
from tests.strategy_three.test_exit_rules import row


def module():
    try:
        return importlib.import_module('core.strategy_three.tail_rules')
    except ModuleNotFoundError:
        pytest.fail('cash B1 tail rules not implemented')


def test_cost_stop_is_close_confirmed_and_not_a_profit_stage():
    rule=module().TailRule('cost7_flight60',signal_low=8.,cost_cont=10.)
    assert rule.on_close(row(continuous_close=9.31,prior_atr20=.1),1) is None
    action=rule.on_close(row(continuous_close=9.3),2)
    assert action.reason=='cost7' and action.target_remaining==0 and rule.stage==0


def test_atr_uses_signal_scale_and_does_not_widen_after_entry():
    rule=module().TailRule('atr3_flight60',signal_low=8.,cost_cont=10.)
    assert rule.on_close(row(continuous_close=9.5,prior_atr20=.2),1) is None
    action=rule.on_close(row(continuous_close=9.4,prior_atr20=4.),2)
    assert action.reason=='atr3'
    bad=module().TailRule('atr3_flight60',signal_low=8.,cost_cont=10.)
    with pytest.raises(ValueError,match='ATR'):
        bad.on_close(row(prior_atr20=float('nan')),1)


def test_half_risk_fill_does_not_arm_profit_but_full_stop_overrides():
    rule=module().TailRule('staged_flight60',signal_low=8.,cost_cont=10.)
    action=rule.on_close(row(continuous_close=9.3),1)
    assert action.target_remaining==.5 and action.stage==0
    rule.on_fill(200,1000,action,complete=False)
    assert rule.stage==0 and rule.remaining_fraction==.8
    assert rule.on_close(row(continuous_close=9.),2).target_remaining==0
    rule.on_fill(300,800,action,complete=True)
    assert rule.stage==0
    profit=rule.on_close(row(continuous_close=10.6,exit_two_bulls=True),3)
    assert profit.reason=='flight_half' and profit.target_remaining==pytest.approx(.25)


def test_atr_prefix_and_history_warmup_are_identical():
    from tests.quant.factors.conftest import random_walk_bars
    m=module();bars=random_walk_bars(42,80)
    full=m.with_atr(bars,bars.iloc[:0])
    sliced=m.with_atr(bars.iloc[40:].reset_index(drop=True),bars.iloc[16:40])
    pd.testing.assert_series_equal(full.prior_atr20.iloc[40:].reset_index(drop=True),sliced.prior_atr20)
    short=m.with_atr(bars.iloc[:65],bars.iloc[:0])
    pd.testing.assert_series_equal(full.prior_atr20.iloc[:65],short.prior_atr20)


def test_new_replay_baseline_preserves_all_original_economics_and_ledger():
    from tests.strategy_three.test_exit_replay import engine
    from tests.strategy_two.test_execution import sample
    from core.strategy_three.profit_rules import ProfitReplay
    m=module();old=engine(sample(80));frame=old.frame.assign(prior_atr20=.1)
    original=ProfitReplay(frame,old.calendar,entry_notional=10_000)
    new=m.TailReplay(frame,old.calendar,entry_notional=10_000)
    a=original.event_policy(old.calendar[0],'pure_flight60')
    b=new.event_policy(old.calendar[0],'pure_flight60')
    pd.testing.assert_frame_equal(pd.DataFrame([a]),pd.DataFrame([b]))


def test_partial_risk_capacity_then_full_stop_keeps_t1_and_actual_shares():
    from tests.strategy_three.test_exit_replay import engine
    from tests.strategy_two.test_execution import sample
    m=module();old=engine(sample(80));bars=old.frame.assign(prior_atr20=.1)
    bars.loc[2,'continuous_close']=9.2
    bars.loc[3,'volume_shares']=1000
    bars.loc[3,'continuous_close']=8.9
    out=m.TailReplay(bars,old.calendar,entry_notional=10_000).event_policy(old.calendar[0],'staged_flight60')
    sells=[f for f in out['ledger'] if f['side']=='sell']
    assert sells[0]['quantity']==100 and sells[0]['reason']=='risk_half7'
    assert sells[-1]['reason']=='cost10' and out['remaining_shares']==0
    assert sum(f['quantity'] for f in sells)==out['entry_quantity']
