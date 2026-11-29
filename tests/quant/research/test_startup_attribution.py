from datetime import date
import importlib
import numpy as np
import pandas as pd
import pytest
from core.quant.engine.costs import CostModel
from core.quant.research.executable_exit_paths import EntryEpisode


def module():
    return importlib.import_module('core.quant.research.startup_attribution')


def fixture():
    days = list(pd.bdate_range('2021-01-04', periods=10).date)
    bars = pd.DataFrame([dict(ts_code='600000.SH', trade_date=d, open=100., high=101.,
        low=99., close=100., continuous_close=100., volume_shares=100000,
        up_limit=200., down_limit=1., is_suspended=False, is_st_approx=False,
        is_tradable=True, is_entry_eligible=True) for d in days])
    return days, bars, EntryEpisode('e', '600000.SH', days[0], days[1], 1000)


def test_snapshot_cost_is_fee_inclusive_and_causal():
    m = module()
    days, bars, entry = fixture()
    costs = CostModel(slippage_rate=.001)
    states, buys = m.snapshot_episode(entry, bars, days, pd.DataFrame(), costs)
    assert list(states.age) == [3, 5]
    fill = buys.iloc[0]
    expected = (fill.price * fill.quantity + fill.commission + fill.stamp_duty + fill.transfer_fee) / fill.quantity
    assert states.average_cost.eq(expected).all()
    assert np.allclose(states.stop_distance, 100 / (expected * .93) - 1)
    changed = bars.copy()
    changed.loc[changed.trade_date.gt(days[5]), 'close'] = 1.
    again, _ = m.snapshot_episode(entry, changed, days, pd.DataFrame(), costs)
    pd.testing.assert_frame_equal(states, again)


def test_snapshot_stock_entitlement_and_missing_quote_calendar():
    m = module()
    days, bars, entry = fixture()
    bars = bars.drop(index=2)
    actions = pd.DataFrame([dict(ts_code=entry.ts_code, record_date=days[2], ex_date=days[3],
        pay_date=days[7], div_listdate=days[8], cash_div=1., stk_div=.5)])
    states, _ = m.snapshot_episode(entry, bars, days, actions, CostModel())
    assert states.iloc[0].trade_date == str(days[4])
    assert states.total_shares.eq(1500).all()
    assert states.pending_shares.eq(500).all()
    assert states.iloc[0].cash_receivable == 1000
    assert states.iloc[0].average_cost < 67


def test_snapshot_excludes_original_stop_trigger_and_later_states():
    m = module()
    days, bars, entry = fixture()
    bars.loc[bars.trade_date.ge(days[3]), ['close', 'open', 'low', 'high']] = 90.
    states, _ = m.snapshot_episode(entry, bars, days, pd.DataFrame(), CostModel())
    assert states.empty


def test_training_purges_whole_episode_before_finite_filter():
    m = module()
    frame = pd.DataFrame(dict(episode_id=['a','a','b'], trade_date=['2020-01-01']*3,
        maturity_date=['2020-12-31','2021-01-01','2020-12-30'], age=[3,5,3],
        target=[0.,0.,.1], x=[1.,np.nan,2.]))
    assert list(m.training_rows(frame, date(2021,1,1), ['age','x']).episode_id) == ['b']


def test_risk_strata_same_day_age_and_ties():
    m = module()
    frame = pd.DataFrame(dict(trade_date=['2021-01-04']*20,age=[3]*10+[5]*10,
        risk_prediction=list(np.arange(10)/10)*2,target=[.1]*8+[-.1]*2+[10.]*8+[-.1]*2))
    result = m.risk_strata(frame)
    assert result.iloc[0].risk_gap == 1.
    assert result.iloc[0].age_groups == 2
    assert result.iloc[0].return_gap == pytest.approx(5.15)
    frame.risk_prediction = .5
    assert m.risk_strata(frame).empty


def test_paired_errors_require_identical_state_keys():
    m = module()
    frame = pd.DataFrame(dict(episode_id=['a','b'],trade_date=['2021-01-04']*2,
        age=[3,3],target=[-.1,.1],risk_prediction=[.8,.2]))
    baseline = frame.copy(); baseline.risk_prediction = .5
    assert m.paired_brier(frame,baseline).iloc[0].improvement == pytest.approx(.21)
    with pytest.raises(ValueError,match='state'):
        m.paired_brier(frame,baseline.iloc[:1])


def test_gate_missing_inference_cannot_pass():
    m = module()
    assert not m.increment_gate(pd.DataFrame(),pd.DataFrame(),pd.DataFrame(),pd.DataFrame())['passed']


def test_gate_requires_both_increment_and_recent_stratification():
    m = module()
    quality = pd.DataFrame(dict(year=range(2021,2027),risk_brier=[.2]*6))
    baseline = quality.assign(risk_brier=.25)
    rows = [dict(period=p,estimate=.01,lower=.001,holm_p=.01,observed_dates=200)
            for p in ['full','2021-2024','2025-2026']]
    strata = pd.DataFrame(rows)
    contrasts = pd.concat([strata.assign(metric=s) for s in ['brier','risk_gap']],ignore_index=True)
    assert m.increment_gate(quality,baseline,contrasts,strata)['passed']
    strata.loc[strata.period.eq('2025-2026'),'estimate'] = -.01
    assert not m.increment_gate(quality,baseline,contrasts,strata)['passed']
    strata.loc[strata.period.eq('2025-2026'),'estimate'] = .01
    contrasts.loc[contrasts.metric.eq('risk_gap') & contrasts.period.eq('full'),'holm_p'] = .1
    assert not m.increment_gate(quality,baseline,contrasts,strata)['passed']
