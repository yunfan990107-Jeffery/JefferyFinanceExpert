"""D46: budget controls and actual first-fill clocks, through the real engine."""
import importlib
from dataclasses import asdict
import pandas as pd
import pytest
from core.quant.contracts import OrderSide
from core.quant.engine.costs import CostModel
from core.quant.engine.corporate_actions import CorporateActionBook
from core.quant.research import strategy_one_d33_rank as r


def module():
    return importlib.import_module('core.quant.research.budgeted_add')


def fixture(mode='half_ma_cross', *, changed=None, actions=None, additional_entry=False):
    m = module()
    days = list(pd.bdate_range('2021-01-04', periods=30).date)
    bars = pd.DataFrame(dict(ts_code='A', trade_date=days, ordinal=range(30), open=100.,
        high=104., low=98., close=103., continuous_close=103., volume_shares=1e6,
        up_limit=1000., down_limit=1., is_suspended=False, is_tradable=True,
        is_entry_eligible=True, is_st_approx=False, ma5=102., ma20=101., ma_cross=False))
    bars.loc[4, 'ma_cross'] = True
    if changed is not None:
        changed(bars)
    if additional_entry:
        bars = pd.concat([bars, bars.assign(ts_code='B')], ignore_index=True)
    spec = r.strategy_for_d23_variant('recent_cohort_any_loss_cap5') if hasattr(r, 'strategy_for_d23_variant') else None
    if spec is None:
        from core.quant.research.strategy_one_d23 import strategy_for_d23_variant
        spec = strategy_for_d23_variant('recent_cohort_any_loss_cap5')
    frame = pd.DataFrame(dict(ts_code=['A'], trade_date=[days[0]], **{r.HIT_COLUMN: [True], r.SCORE_COLUMN: [1.]}))
    if additional_entry:
        frame = pd.concat([frame, frame.assign(ts_code='B', trade_date=days[4])], ignore_index=True)
    states = {}
    costs = CostModel()
    rules = m.AnchoredExitRules(spec, frame, bars, params=r.FIXED_EXIT_PARAMS, states=states)
    raw = r._SignalExecutor(spec, frame, rules, costs)
    overlay = m.BudgetedAddExecutor(raw, raw=raw, states=states, mode=mode, strong_dates=set(), costs=costs)
    from core.quant.research.startup_risk_policy import RiskPolicyEngine
    engine = RiskPolicyEngine(bars, 1e6, costs, corporate_actions=CorporateActionBook(
        pd.DataFrame() if actions is None else actions), cancelled=set())
    r._reset_order_counter()
    result = engine.run(overlay)
    return days, bars, overlay, result


def test_reservation_and_lot_sizing_include_slippage_minimum_fees_and_buffer():
    m = module(); costs = CostModel(slippage_rate=.001)
    assert m.buy_reserve(100, 10., costs) == pytest.approx(1001 + 5 + .01 + 2.002)
    assert m.add_quantity(1001., 1006., 10., costs) == 0
    assert m.add_quantity(1001., 1009., 10., costs) == 100
    assert m.add_quantity(999., 1e6, 10., costs) == 0


def test_one_add_uses_next_open_and_original_twenty_day_clock():
    days, _, overlay, result = fixture()
    buys = [f for f in result.fills if f.side == OrderSide.BUY]
    assert len(buys) == 2 and buys[1].trade_date == days[5]
    assert buys[0].quantity == 400 and buys[1].quantity == 400
    assert result.fills[-1].trade_date == days[21]
    assert result.fills[-1].reason == 'max_holding'
    assert len(overlay.requests) == 1 and overlay.requests[0]['age'] == 4
    assert all(s['entry_date'] == days[1] for s in overlay.samples)


def test_add_day_stop_is_not_skipped_because_new_shares_are_t1_locked():
    def change(b):
        b.loc[5:, ['close', 'continuous_close']] = 90.
    days, _, _, result = fixture(changed=change)
    assert len(result.fills) == 3
    assert result.fills[-1].reason == 'stop_loss' and result.fills[-1].trade_date == days[6]
    assert result.fills[-1].quantity == sum(f.quantity for f in result.fills[:-1])


@pytest.mark.parametrize('partial', [False, True])
def test_failed_or_partial_add_is_one_attempt_without_retry(partial):
    def change(b):
        b.loc[5, 'volume_shares'] = 1000. if partial else 0.
        if not partial:
            b.loc[5, 'is_suspended'] = True
        b.loc[6:9, 'ma_cross'] = True
    _, _, overlay, result = fixture(changed=change)
    additions = [f for f in result.fills if f.reason.startswith('d46_add_')]
    assert len(overlay.requests) == 1
    assert sum(f.quantity for f in additions) == (100 if partial else 0)


def test_existing_full_exit_takes_priority_over_add_signal():
    def change(b):
        b.loc[4, 'is_st_approx'] = True
    _, _, overlay, result = fixture(changed=change)
    assert not overlay.requests and result.fills[-1].reason == 'st_approx'


def test_partial_original_exit_keeps_add_blocked_even_after_price_recovers():
    def change(b):
        b.loc[3, ['close', 'continuous_close']] = 90.
        b.loc[4, 'volume_shares'] = 1000.
    _, _, overlay, result = fixture(changed=change)
    assert not overlay.requests
    assert not [f for f in result.fills if f.reason.startswith('d46_add_')]


def test_reclaim_requires_observed_pullback_and_fresh_cross():
    def change(b):
        b.loc[1, ['close', 'continuous_close']] = 110.
        b.loc[2:3, ['close', 'continuous_close']] = 104.
        b.loc[2:3, 'ma5'] = 106.
    days, _, overlay, result = fixture('half_reclaim', changed=change)
    assert len(overlay.requests) == 1 and overlay.requests[0]['trade_date'] == days[4]
    assert [f.trade_date for f in result.fills if f.reason.startswith('d46_add_')] == [days[5]]


def test_future_prices_do_not_change_earlier_add_request():
    _, _, a, _ = fixture()
    def change(b):
        b.loc[6:, ['close', 'continuous_close', 'ma5', 'ma20']] = 200.
    _, _, b, _ = fixture(changed=change)
    assert a.requests == b.requests


def test_fixed_control_only_attempts_age_five_and_none_never_adds():
    days, _, overlay, result = fixture('half_fixed5')
    assert overlay.requests[0]['trade_date'] == days[5]
    assert [f.trade_date for f in result.fills if f.reason.startswith('d46_add_')] == [days[6]]
    _, _, no_add, result = fixture('half_none')
    assert not no_add.requests and len(result.fills) == 2


def test_independent_multi_buy_ledger_rejects_changed_equity():
    days, bars, overlay, result = fixture()
    review = importlib.import_module('core.quant.research.budgeted_add_review')
    fills = pd.DataFrame([asdict(f) for f in result.fills])
    actions = pd.DataFrame(columns=['ts_code', 'effective_date', 'cash_amount', 'stock_shares'])
    check = review.validate_ledger(fills, actions, pd.DataFrame(overlay.samples), result.equity_curve, bars, CostModel())
    assert check['added_episodes'] == 1
    bad = result.equity_curve.copy(); bad.loc[8, 'equity'] += 1.
    with pytest.raises(ValueError, match='equity'):
        review.validate_ledger(fills, actions, pd.DataFrame(overlay.samples), bad, bars, CostModel())


def test_runner_saves_add_fill_and_clock_audits_with_resumable_identity(tmp_path, monkeypatch):
    m = importlib.import_module('core.quant.research.strategy_one_d46')
    days, bars, _, _ = fixture()
    from core.quant.research.strategy_one_d23 import strategy_for_d23_variant
    signals = pd.DataFrame(dict(ts_code=['A'], trade_date=[days[0]], entry_hit=[True], rank_score=[1.]))
    prepared = (strategy_for_d23_variant('recent_cohort_any_loss_cap5'), bars, signals, None, set(),
        CorporateActionBook(), pd.Series(100., index=pd.to_datetime(days)), days, {})
    monkeypatch.setattr(m, 'OUTPUT', tmp_path)
    row = m.run_account('d23', 'half_ma_cross', prepared, 'test')
    assert row['actual_added_episodes'] == 1 and row['add_requests'] == 1
    assert m.verify_completed(tmp_path/'d23_half_ma_cross', 'test')


def test_initial_budget_reserves_cash_before_addition():
    # Real wrapper budget helper must not spend the minimum-fee/buffer reserve.
    m = module(); costs = CostModel()
    reserve = m.buy_reserve(1000, 100., costs)
    quantity = m.add_quantity(50000., 110000.-reserve, 100., costs)
    assert quantity == 0  # residual < one 100-share lot including fees


def test_add_with_stock_rights_does_not_drop_pending_cost():
    days = list(pd.bdate_range('2021-01-04', periods=30).date)
    actions = pd.DataFrame([dict(ts_code='A', record_date=days[6], ex_date=days[7], pay_date=days[7],
        div_listdate=days[25], cash_div=0., stk_div=.5)])
    def change(b):
        b.loc[7:, ['open', 'close', 'continuous_close']] = 70.
    _, bars, overlay, result = fixture(changed=change, actions=actions)
    review = importlib.import_module('core.quant.research.budgeted_add_review')
    check = review.validate_ledger(pd.DataFrame([asdict(f) for f in result.fills]),
        pd.DataFrame([asdict(e) for e in result.corporate_actions]), pd.DataFrame(overlay.samples),
        result.equity_curve, bars, CostModel())
    assert check['added_episodes'] == 1


def test_independent_budget_audit_rejects_request_above_prepaid_lots():
    _, bars, overlay, result = fixture()
    review = importlib.import_module('core.quant.research.budgeted_add_review')
    samples = pd.DataFrame(overlay.samples)
    requests = pd.DataFrame(overlay.requests)
    orders = pd.DataFrame([asdict(o) for o in result.orders])
    assert review.validate_budget(samples, requests, orders, result.equity_curve, bars,
        CostModel(), 'half_ma_cross')['requests'] == 1
    changed = requests.copy(); changed.loc[0, 'quantity'] += 100
    with pytest.raises(ValueError, match='request'):
        review.validate_budget(samples, changed, orders, result.equity_curve, bars, CostModel(), 'half_ma_cross')


def test_independent_state_audit_rejects_peak_from_future():
    _, bars, overlay, result = fixture()
    review = importlib.import_module('core.quant.research.budgeted_add_review')
    samples = pd.DataFrame(overlay.samples); samples.loc[0, 'peak'] += 100.
    with pytest.raises(ValueError, match='peak'):
        review.validate_ledger(pd.DataFrame([asdict(f) for f in result.fills]),
            pd.DataFrame(columns=['ts_code', 'effective_date', 'cash_amount', 'stock_shares']), samples,
            result.equity_curve, bars, CostModel())


def test_independent_reserve_includes_new_initial_orders_on_held_stock_days():
    days, bars, overlay, result = fixture(additional_entry=True)
    review = importlib.import_module('core.quant.research.budgeted_add_review')
    samples = pd.DataFrame(overlay.samples)
    assert samples.loc[samples.trade_date.eq(days[4]), 'initial_reserve'].min() > 0
    assert review.validate_budget(samples, pd.DataFrame(overlay.requests),
        pd.DataFrame([asdict(o) for o in result.orders]), result.equity_curve, bars,
        CostModel(), 'half_ma_cross')['requests'] == 1


def test_opening_exposure_reports_gap_overshoot_without_pretending_hard_cap():
    def change(b):
        b.loc[5, 'open'] = 150.
        b.loc[5, 'high'] = 151.
    _, bars, overlay, result = fixture(changed=change)
    m = importlib.import_module('core.quant.research.budgeted_add_diagnostics')
    rows = m.opening_exposures(pd.DataFrame(overlay.samples), pd.DataFrame(overlay.requests),
        pd.DataFrame([asdict(f) for f in result.fills]), result.equity_curve, bars)
    assert len(rows) == 1 and rows.iloc[0].opening_position_exposure > .1
    assert rows.iloc[0].opening_above10pct and rows.iloc[0].positive_open_gap
    assert rows.iloc[0].actual_buy_cost_above_plan


def test_artifact_manifest_excludes_invalid_drafts_and_itself(tmp_path):
    m = importlib.import_module('core.quant.research.budgeted_add_diagnostics')
    (tmp_path/'valid.csv').write_text('ok', encoding='utf-8')
    (tmp_path/'manifest.json').write_text('{}', encoding='utf-8')
    (tmp_path/'invalid-pre-exit-latch').mkdir()
    (tmp_path/'invalid-pre-exit-latch'/'draft.csv').write_text('bad', encoding='utf-8')
    assert set(m.artifact_hashes(tmp_path)) == {'valid.csv'}
