"""D48 causal close-time budgets, tested with the actual daily broker."""
from dataclasses import replace
import importlib
import numpy as np
import pandas as pd
import pytest
from core.quant.contracts import OrderRequest, OrderSide
from core.quant.engine.backtest import MarketView
from core.quant.engine.costs import CostModel
from core.quant.engine.portfolio import Portfolio


def module():
    return importlib.import_module('core.quant.research.execution_budget')


def fixture(mode, *, cash=18000., next_open=10., quantity=1000, close=10.):
    days = list(pd.bdate_range('2021-01-04', periods=3).date)
    bars = pd.DataFrame([dict(ts_code=c, trade_date=d, open=close if i == 0 else next_open,
        high=100., low=1., close=close, volume_shares=1e6, up_limit=100., down_limit=.1,
        is_suspended=False, is_tradable=True, is_entry_eligible=True, is_st_approx=False)
        for i, d in enumerate(days) for c in ['A', 'B']])
    buys = [OrderRequest(c, c, OrderSide.BUY, days[0], days[0], quantity, reason='entry') for c in ['A', 'B']]
    provider = lambda day, *_: buys if day == days[0] else []
    m = module(); costs = CostModel(slippage_rate=.001)
    overlay = m.ExecutionBudget(provider, mode, costs)
    engine = m.BudgetAuditEngine(bars, cash, costs, cancelled=set())
    result = engine.run(overlay)
    return days, overlay, engine, result


@pytest.mark.parametrize('mode,quantities', [('baseline', [1000, 1000]), ('weight9', [1000, 1000]),
    ('priority', [1000, 700]), ('proportional', [800, 800])])
def test_batch_budget_preserves_rank_and_never_enlarges(mode, quantities):
    _, overlay, _, result = fixture(mode)
    assert [x.quantity for x in result.orders] == quantities
    assert [x.order_id for x in result.orders] == ['A', 'B']
    assert [x['original_quantity'] for x in overlay.requests] == [1000, 1000]
    assert len(result.fills) == (1 if mode in ['baseline', 'weight9'] else 2)
    assert result.equity_curve.cash.min() >= 0


def test_fee_buffer_minimum_commission_and_zero_lot_are_reserved():
    m = module(); costs = CostModel(slippage_rate=.001)
    assert m.reserve(100, 10., costs) == pytest.approx(1001 + 5 + .01 + 2.002)
    _, overlay, _, result = fixture('priority', cash=1006.)
    assert not result.orders and all(x['quantity'] == 0 for x in overlay.requests)


def test_proportional_rounding_never_overspends_many_minimum_fees():
    m = module(); costs = CostModel(slippage_rate=.001)
    days, _, _, _ = fixture('baseline')
    orders = [OrderRequest(str(i), str(i), OrderSide.BUY, days[0], days[0], 100) for i in range(20)]
    bars = pd.DataFrame(dict(ts_code=[str(i) for i in range(20)], trade_date=days[0], close=1.))
    overlay = m.ExecutionBudget(lambda *_: orders, 'proportional', costs)
    output = overlay(days[0], Portfolio(2000.), MarketView.from_records(bars))
    assert not output  # every sub-lot allocation expires, no replacement


def test_future_open_does_not_change_close_orders_but_can_still_reject():
    _, a, _, result_a = fixture('priority', next_open=10.)
    _, b, engine_b, result_b = fixture('priority', next_open=30.)
    assert a.requests == b.requests
    assert len(result_a.fills) == 2 and not result_b.fills
    assert result_b.reject_counts == {'insufficient_cash': 2}
    assert [x['order_id'] for x in engine_b.attempts] == ['A', 'B']
    assert all(x['cash_before'] == 18000. for x in engine_b.attempts)


def test_cash_available_today_does_not_include_future_sell_proceeds():
    m = module(); days, _, _, _ = fixture('baseline')
    sell = OrderRequest('S', 'C', OrderSide.SELL, days[0], days[0], 999, persistent=True, reason='stop_loss')
    buy = OrderRequest('B', 'A', OrderSide.BUY, days[0], days[0], 1000)
    overlay = m.ExecutionBudget(lambda *_: [sell, buy], 'priority', CostModel())
    market = MarketView.from_records(pd.DataFrame(dict(ts_code=['A'], trade_date=[days[0]], close=[10.])))
    output = overlay(days[0], Portfolio(0.), market)
    assert output == [sell] and output[0] is sell


@pytest.mark.parametrize('change', [{'quantity': 101}, {'quantity': 0}, {'persistent': True}, {'price_field': 'close'}])
def test_unsupported_buy_fails_closed(change):
    m = module(); days, _, _, _ = fixture('baseline')
    buy = replace(OrderRequest('A', 'A', OrderSide.BUY, days[0], days[0], 100), **change)
    overlay = m.ExecutionBudget(lambda *_: [buy], 'priority', CostModel())
    market = MarketView.from_records(pd.DataFrame(dict(ts_code=['A'], trade_date=[days[0]], close=[10.])))
    with pytest.raises(ValueError):
        overlay(days[0], Portfolio(1e6), market)


@pytest.mark.parametrize('price', [0., -1., float('nan'), float('inf')])
def test_invalid_current_price_fails_closed(price):
    m = module(); days, _, _, _ = fixture('baseline')
    buy = OrderRequest('A', 'A', OrderSide.BUY, days[0], days[0], 100)
    overlay = m.ExecutionBudget(lambda *_: [buy], 'priority', CostModel())
    market = MarketView.from_records(pd.DataFrame(dict(ts_code=['A'], trade_date=[days[0]], close=[price])))
    with pytest.raises(ValueError):
        overlay(days[0], Portfolio(1e6), market)


def test_attempt_journal_keeps_rejections_and_actual_cash_debit():
    days, _, engine, result = fixture('baseline')
    assert len(engine.attempts) == len(result.decisions) == 2
    assert engine.attempts[0]['trade_date'] == days[1]
    assert engine.attempts[0]['cash_before'] - engine.attempts[0]['cash_after'] == pytest.approx(10015.1)
    assert engine.attempts[1]['reject_reason'] == 'insufficient_cash'
    assert engine.attempts[1]['status'] == 'rejected'
    assert engine.attempts[1]['cash_before'] == engine.attempts[1]['cash_after']


def test_proportional_accounts_for_non_scaling_minimum_fees():
    m = module(); days, _, _, _ = fixture('baseline')
    buys = [OrderRequest(c, c, OrderSide.BUY, days[0], days[0], 10000) for c in ['A', 'B']]
    market = MarketView.from_records(pd.DataFrame(dict(ts_code=['A', 'B'], trade_date=days[0], close=.01)))
    overlay = m.ExecutionBudget(lambda *_: buys, 'proportional', CostModel(slippage_rate=.001))
    output = overlay(days[0], Portfolio(100.), market)
    assert len(output) == 2 and output[0].quantity == output[1].quantity
    assert sum(row['reserve'] for row in overlay.requests) <= 100.


@pytest.mark.parametrize('close', [10.,36.15])
def test_independent_review_accepts_real_engine_and_catches_tampered_budget(close):
    review = importlib.import_module('core.quant.research.execution_budget_review')
    _, overlay, engine, result = fixture('priority', cash=180000., close=close, next_open=close)
    frames = dict(requests=pd.DataFrame(overlay.requests), batches=pd.DataFrame(overlay.batches),
        source=pd.DataFrame(overlay.source_orders), orders=pd.DataFrame([vars(o) for o in result.orders]),
        attempts=pd.DataFrame(engine.attempts), curve=result.equity_curve,
        quotes=engine.market._bars.reset_index(drop=True), costs=engine.cost_model, mode='priority')
    checked = review.validate_orders(**frames)
    assert checked['requests'] == 2 and checked['attempts'] == 2
    frames['requests'].loc[0, 'reserve'] += 1.
    with pytest.raises(ValueError, match='reserve'):
        review.validate_orders(**frames)


def test_independent_review_catches_unauthorized_quantity_and_cash_journal():
    review = importlib.import_module('core.quant.research.execution_budget_review')
    _, overlay, engine, result = fixture('priority')
    def frames():
        return dict(requests=pd.DataFrame(overlay.requests), batches=pd.DataFrame(overlay.batches),
            source=pd.DataFrame(overlay.source_orders), orders=pd.DataFrame([vars(o) for o in result.orders]),
            attempts=pd.DataFrame(engine.attempts), curve=result.equity_curve,
            quotes=engine.market._bars.reset_index(drop=True), costs=engine.cost_model, mode='priority')
    changed = frames(); changed['orders'].loc[0, 'quantity'] += 100
    with pytest.raises(ValueError, match='order'):
        review.validate_orders(**changed)
    changed = frames(); changed['attempts'].loc[0, 'cash_after'] += 1.
    with pytest.raises(ValueError, match='cash'):
        review.validate_orders(**changed)


def test_close_budget_normalizes_numpy_scalar_to_broker_rounding():
    m = module(); costs = CostModel(slippage_rate=.001)
    assert m.reserve(2600, np.float64(36.15), costs) == m.reserve(2600, 36.15, costs)


def test_independent_interval_review_catches_changed_interval():
    review = importlib.import_module('core.quant.research.execution_budget_review')
    from core.quant.research.calendar_statistics import calendar_bootstrap
    from core.quant.research.broad_review import paired_log_returns
    days = pd.bdate_range('2021-01-01', periods=90)
    a = pd.DataFrame(dict(trade_date=days, equity=100*np.exp(np.sin(np.arange(90))/100)))
    b = pd.DataFrame(dict(trade_date=days, equity=100*np.exp(np.arange(90)/1000)))
    saved = calendar_bootstrap(paired_log_returns(a,b), days[1:], block_length=60, samples=1000, seed=7)
    table = pd.DataFrame([dict(candidate_id='a', reference='b', period='full', holm_p=saved['p_centered'], **saved)])
    assert review.validate_intervals(table, {'a':a, 'b':b}) == 1
    table.loc[0, 'upper'] += .01
    with pytest.raises(ValueError, match='interval'):
        review.validate_intervals(table, {'a':a, 'b':b})


def test_archive_verifier_also_protects_invalid_attempt_evidence(tmp_path):
    import json
    import hashlib
    review = importlib.import_module('core.quant.research.execution_budget_review')
    file = tmp_path/'invalid.txt'; file.write_text('invalid attempt', encoding='utf-8')
    saved = dict(output_hashes={}, source_hashes={}, code_hashes={},
        invalid_attempt_hashes={'invalid.txt': hashlib.sha256(file.read_bytes()).hexdigest()})
    (tmp_path/'manifest.json').write_text(json.dumps(saved), encoding='utf-8')
    assert review.verify_archive(tmp_path)['invalid_attempt_hashes'] == 1
    file.write_text('tampered', encoding='utf-8')
    with pytest.raises(ValueError, match='invalid'):
        review.verify_archive(tmp_path)


def test_independent_review_handles_missing_next_day_quote_rejection():
    m = module(); review = importlib.import_module('core.quant.research.execution_budget_review')
    days, original, old_engine, _ = fixture('priority')
    bars = old_engine.market._bars.reset_index(drop=True)
    bars = bars.loc[~(bars.ts_code.eq('A') & bars.trade_date.eq(days[1]))]
    overlay = m.ExecutionBudget(original.provider, 'priority', old_engine.cost_model)
    engine = m.BudgetAuditEngine(bars, 18000., old_engine.cost_model, cancelled=set())
    result = engine.run(overlay)
    assert result.reject_counts == {'data_quality': 1}
    checked = review.validate_orders(pd.DataFrame(overlay.requests), pd.DataFrame(overlay.batches),
        pd.DataFrame(overlay.source_orders), pd.DataFrame([vars(o) for o in result.orders]),
        pd.DataFrame(engine.attempts), result.equity_curve, bars, engine.cost_model, 'priority')
    assert checked['attempts'] == 2
