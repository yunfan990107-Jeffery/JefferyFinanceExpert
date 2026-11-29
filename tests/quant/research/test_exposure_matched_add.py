"""D49: past-only calibration and unlevered real order sizing."""
import importlib
import numpy as np
import pandas as pd
import pytest
from core.quant.engine.costs import CostModel
from core.quant.research import strategy_one_d33_rank as r


def module():
    return importlib.import_module('core.quant.research.exposure_matched_add')


def data():
    days = pd.bdate_range('2016-01-04', '2022-01-10')
    base = pd.DataFrame(dict(trade_date=days, exposure=.4))
    add = base.assign(exposure=.24)
    return add, base


def test_calibration_uses_only_past_dates_and_no_returns():
    m = module(); add, base = data()
    weights = m.annual_weights(add, base, [2021,2022])
    assert weights.weight.tolist() == pytest.approx([.06,.06])
    assert weights.iloc[0].training_last < '2021-01-01'
    altered = add.copy(); altered.loc[altered.trade_date.dt.year.ge(2021), 'exposure'] = .9
    revised = m.annual_weights(altered, base, [2021,2022])
    assert revised.iloc[0].weight == weights.iloc[0].weight
    assert revised.iloc[1].weight > weights.iloc[1].weight


@pytest.mark.parametrize('ratio,expected', [(.05,.05), (.6,.06), (2.,.10)])
def test_weights_are_bounded_without_future_leverage(ratio, expected):
    add, base = data(); add.exposure = base.exposure*ratio
    assert module().annual_weights(add,base,[2021]).iloc[0].weight == pytest.approx(expected)


def test_misaligned_nonfinite_or_duplicate_calibration_fails_closed():
    m = module(); add, base = data()
    for bad in [add.iloc[1:], pd.concat([add,add.iloc[:1]]), add.assign(exposure=np.nan)]:
        with pytest.raises(ValueError):
            m.annual_weights(bad,base,[2021])


def engine_fixture(year, weights):
    m = module()
    from core.quant.research.strategy_one_d23 import strategy_for_d23_variant
    from core.quant.research.execution_budget import BudgetAuditEngine
    from core.quant.research.budgeted_add import AnchoredExitRules
    days = list(pd.bdate_range(f'{year}-01-04', periods=30).date)
    bars = pd.DataFrame(dict(ts_code='A', trade_date=days, ordinal=range(30), open=10.,
        high=11., low=9., close=10., continuous_close=10., volume_shares=1e7,
        up_limit=100., down_limit=1., is_suspended=False, is_tradable=True,
        is_entry_eligible=True, is_st_approx=False, ma5=10., ma20=10.))
    spec = strategy_for_d23_variant('recent_cohort_any_loss_cap5')
    frame = pd.DataFrame(dict(ts_code=['A'],trade_date=[days[0]],**{r.HIT_COLUMN:[True],r.SCORE_COLUMN:[1.]}))
    costs = CostModel(slippage_rate=.001)
    raw = r._SignalExecutor(spec,frame,AnchoredExitRules(spec,frame,bars,params=r.FIXED_EXIT_PARAMS,states={}),costs)
    provider = m.AnnualWeightExecutor(raw,raw=raw,weights=weights)
    engine = BudgetAuditEngine(bars,1e6,costs,cancelled=set())
    result = engine.run(provider)
    return days, provider, result


def test_actual_engine_uses_frozen_year_weight_and_original_exit_clock():
    days, provider, result = engine_fixture(2021,{2021:.065})
    assert [x.quantity for x in result.fills] == [6500,6500]
    assert result.fills[0].trade_date == days[1]
    assert result.fills[-1].trade_date == days[21] and result.fills[-1].reason == 'max_holding'
    assert {x['weight'] for x in provider.context} == {.065}


def test_precalibration_weight_is_five_percent_and_missing_year_is_error():
    _, provider, result = engine_fixture(2020,{2021:.065})
    assert result.fills[0].quantity == 5000
    with pytest.raises(ValueError,match='year'):
        engine_fixture(2021,{2022:.065})


def test_period_metrics_include_first_day_from_previous_close():
    curve = pd.DataFrame(dict(trade_date=['2020-12-31','2021-01-04','2021-01-05'],equity=[100.,90.,99.]))
    metrics = module().period_metrics(curve,2021,2021)
    assert metrics['max_drawdown'] == pytest.approx(.1)
    assert metrics['total_return'] == pytest.approx(-.01)


def test_independent_calibration_rejects_tampered_or_future_cutoff():
    review = importlib.import_module('core.quant.research.exposure_matched_add_review')
    add,original = data()
    table = module().annual_weights(add,original,[2021,2022]).assign(policy='match_fixed5')
    assert review.validate_calibration(table,{'match_fixed5':add},original) == 2
    table.loc[0,'training_last'] = '2021-01-04'
    with pytest.raises(ValueError,match='calibration'):
        review.validate_calibration(table,{'match_fixed5':add},original)


def test_independent_control_quantity_rejects_changed_target():
    review = importlib.import_module('core.quant.research.exposure_matched_add_review')
    from dataclasses import asdict
    days,provider,result = engine_fixture(2021,{2021:.065})
    orders = pd.DataFrame([asdict(x) for x in result.orders])
    context = pd.DataFrame(provider.context)
    quote = pd.DataFrame(dict(ts_code='A',trade_date=days,close=10.))
    assert review.validate_targets(orders,context,quote,{2021:.065},100) == 1
    orders.loc[0,'quantity'] += 100
    with pytest.raises(ValueError,match='quantity'):
        review.validate_targets(orders,context,quote,{2021:.065},100)


@pytest.mark.parametrize('bp',[10,20])
def test_warmup_parity_uses_same_cost_reference(bp):
    review = importlib.import_module('core.quant.research.exposure_matched_add_review')
    old10 = pd.DataFrame(dict(trade_date=['2020-12-30','2020-12-31'],equity=[100.,101.]))
    peer = old10.assign(equity=[100.,100.5]) if bp==20 else old10.copy()
    review.validate_warmup(peer,old10,peer.copy(),bp)
    bad = peer.copy(); bad.loc[1,'equity'] += 1
    with pytest.raises(AssertionError):
        review.validate_warmup(bad,old10,peer,bp)
