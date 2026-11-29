import importlib

import pandas as pd
import pytest

from core.strategy_three.profit_rules import ProfitReplay, ProfitRule
from tests.strategy_three.test_strict12_account import inputs


def module():
    try:
        return importlib.import_module('core.strategy_three.stall4')
    except ModuleNotFoundError:
        pytest.fail('isolated four-day failure rule not implemented')


def bar(close=10.):
    return dict(continuous_close=close, exit_bbi=9., exit_two_bulls=False)


def test_fourth_market_close_triggers_only_if_never_escaped():
    rule = module().Stall4Rule('stall4_flight60', signal_low=0., cost_cont=10.)
    for held in (1, 2, 3):
        assert rule.on_close(bar(10.1), held) is None
    assert rule.on_close(bar(10.1), 4).reason == 'failed_to_escape'
    escaped = module().Stall4Rule('stall4_flight60', signal_low=0., cost_cont=10.)
    assert escaped.on_close(bar(10.3), 2) is None
    assert escaped.on_close(bar(9.), 4) is None


def test_missing_quote_is_not_future_information_or_clock_reset():
    rule = module().Stall4Rule('stall4_flight60', signal_low=0., cost_cont=10.)
    rule.on_close(bar(10.1), 1)
    assert rule.on_close(None, 3) is None
    assert rule.on_close(None, 4).reason == 'failed_to_escape'
    assert rule.on_close(None, 60).reason == 'time_limit'


def test_reference_rule_and_full_event_are_unchanged():
    old = ProfitRule('pure_flight60', signal_low=0., cost_cont=10.)
    new = module().Stall4Rule('pure_flight60', signal_low=0., cost_cont=10.)
    for held in range(1, 61):
        assert old.on_close(bar(), held) == new.on_close(bar(), held)
    days, frame = inputs()
    event = module().Stall4Replay(frame, days).event_policy(days[0], 'pure_flight60')
    assert event == ProfitReplay(frame, days).event_policy(days[0], 'pure_flight60')


def test_failure_sells_next_open_and_later_prices_do_not_change_prior_fills():
    days, frame = inputs()
    a = module().Stall4Replay(frame, days).event_policy(days[0], 'stall4_flight60')
    assert a['exit_signal_date'] == days[4] and a['exit_date'] == days[5]
    frame.loc[frame.trade_date > days[5], ['open', 'close', 'continuous_close']] = 100.
    b = module().Stall4Replay(frame, days).event_policy(days[0], 'stall4_flight60')
    assert a == b


def test_operational_selection_rejects_do_not_lock_and_open_positions_do():
    m = module()
    rows = [dict(ts_code='X', signal_date=d, entry_date=e, exit_index=i, status=s)
            for d, e, i, s in [(1,None,None,'rejected'),(2,3,5,'closed'),(4,5,6,'closed'),
                                (5,6,None,'open'),(7,8,9,'closed')]]
    out = m.select_operational(pd.DataFrame(rows), {i:i for i in range(10)}, 10)
    assert out.signal_date.tolist() == [1, 2, 5]


def test_statistical_family_preserves_all_previous_thirty_four():
    try:
        study = importlib.import_module('core.strategy_three.stall4_study')
    except ModuleNotFoundError:
        pytest.fail('registered four-test analysis not implemented')
    old = pd.DataFrame(dict(cohort=['prior'] * 34, policy=list(map(str, range(34))), p_value=[.5] * 34))
    new = [dict(comparison_id=str(i), p_value=.2) for i in range(4)]
    family = study.testing_family(old, new)
    pd.testing.assert_frame_equal(family.iloc[:34][list(old)].reset_index(drop=True), old)
    assert len(family) == 38 and family.global_holm38.between(0, 1).all()
    with pytest.raises(ValueError):
        study.testing_family(old, new[:3])


@pytest.mark.parametrize('bp', [10, 20])
def test_independent_event_arithmetic_uses_the_actual_cost_level(bp):
    try:
        audit = importlib.import_module('core.strategy_three.stall4_audit').audit_actual_event
    except ModuleNotFoundError:
        pytest.fail('actual-cost event audit not implemented')
    from core.strategy_two.costs import HistoricalCostSchedule
    from core.quant.engine.costs import CostModel
    days, frame = inputs()
    engine = module().Stall4Replay(frame, days)
    engine.schedule = HistoricalCostSchedule(CostModel(slippage_rate=bp / 10000))
    event = engine.event_policy(days[0], 'stall4_flight60')
    quotes = {days[i]: bar for i, bar in engine.bars.items()}
    audit(event, bp, quotes)
    import copy
    bad = copy.deepcopy(event)
    bad['ledger'][0]['commission'] += 1
    with pytest.raises(AssertionError):
        audit(bad, bp, quotes)


def test_reference_index_preserves_composite_key_fields_for_full_parity():
    try:
        build = importlib.import_module('core.strategy_three.stall4_recovery').reference_index
    except ModuleNotFoundError:
        pytest.fail('reference-key metadata recovery not implemented')
    frame = pd.DataFrame([dict(ts_code='600000.SH', signal_date=1, return_10=.02)])
    indexed = build(frame)
    assert indexed[('600000.SH', 1)] == frame.iloc[0].to_dict()
