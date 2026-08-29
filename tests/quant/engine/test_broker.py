"""broker.py：日线撮合、拒单原因与成交费用。"""
from __future__ import annotations

from datetime import date

import pytest

from core.quant.contracts import (
    OrderRequest,
    OrderSide,
    OrderStatus,
    RejectReason,
)
from core.quant.engine.broker import Broker
from core.quant.engine.costs import CostModel
from core.quant.engine.portfolio import Portfolio, Position
from tests.quant.engine.conftest import make_bars, set_cell


def _bar(bars, day_index, ts_code="600000.SH"):
    return bars[(bars["ts_code"] == ts_code)].iloc[day_index]


def _order(side=OrderSide.BUY, quantity=100, persistent=False, price_field="open"):
    return OrderRequest(
        order_id="o1",
        ts_code="600000.SH",
        side=side,
        signal_date=date(2024, 1, 2),
        target_date=date(2024, 1, 3),
        quantity=quantity,
        persistent=persistent,
        price_field=price_field,
    )


class TestBroker:
    def setup_method(self):
        self.broker = Broker(CostModel())
        self.portfolio = Portfolio(initial_capital=100_000)

    def test_fill_at_open_price(self):
        bars = make_bars(["600000.SH"], 10)
        bar = _bar(bars, 5)
        decision = self.broker.execute(_order(), bar, self.portfolio)
        assert decision.status == OrderStatus.FILLED
        assert decision.fill.price == pytest.approx(float(bar["open"]))

    def test_fill_at_close_price_when_requested(self):
        bars = make_bars(["600000.SH"], 10)
        bar = _bar(bars, 5)
        decision = self.broker.execute(
            _order(price_field="close"), bar, self.portfolio
        )
        assert decision.status == OrderStatus.FILLED
        assert decision.fill.price == pytest.approx(float(bar["close"]))

    def test_fill_at_continuous_close_uses_adjusted_price_basis(self):
        bars = make_bars(["600000.SH"], 10)
        bar = _bar(bars, 5).copy()
        bar["continuous_close"] = float(bar["close"]) * 2.0
        decision = self.broker.execute(
            _order(price_field="continuous_close"), bar, self.portfolio
        )
        assert decision.status == OrderStatus.FILLED
        assert decision.fill.price == pytest.approx(bar["continuous_close"])

    def test_missing_bar_rejected(self):
        decision = self.broker.execute(_order(), None, self.portfolio)
        assert decision.status == OrderStatus.REJECTED
        assert decision.reject_reason == RejectReason.DATA_QUALITY

    def test_insufficient_cash(self):
        bars = make_bars(["600000.SH"], 10)
        tiny = Portfolio(initial_capital=100.0)
        decision = self.broker.execute(_order(quantity=1000), _bar(bars, 5), tiny)
        assert decision.status == OrderStatus.REJECTED
        assert decision.reject_reason == RejectReason.INSUFFICIENT_CASH

    def test_insufficient_position(self):
        bars = make_bars(["600000.SH"], 10)
        decision = self.broker.execute(
            _order(side=OrderSide.SELL), _bar(bars, 5), self.portfolio
        )
        assert decision.status == OrderStatus.REJECTED
        assert decision.reject_reason == RejectReason.INSUFFICIENT_POSITION

    def test_full_position_odd_lot_created_by_corporate_action_can_be_sold(self):
        bars = make_bars(["600000.SH"], 10)
        self.portfolio.positions["600000.SH"] = Position(
            shares=150,
            cost_amount=1_500.0,
        )

        decision = self.broker.execute(
            _order(side=OrderSide.SELL, quantity=150, persistent=True),
            _bar(bars, 5),
            self.portfolio,
        )

        assert decision.status == OrderStatus.FILLED
        assert decision.fill.quantity == 150

    def test_partial_odd_lot_sell_is_rejected(self):
        bars = make_bars(["600000.SH"], 10)
        self.portfolio.positions["600000.SH"] = Position(
            shares=250,
            cost_amount=2_500.0,
        )

        decision = self.broker.execute(
            _order(side=OrderSide.SELL, quantity=150, persistent=True),
            _bar(bars, 5),
            self.portfolio,
        )

        assert decision.status == OrderStatus.REJECTED
        assert decision.reject_reason == RejectReason.INVALID_LOT

    def test_t_plus_one_rejects_same_day_sell(self):
        from core.quant.contracts import Fill, OrderSide as S

        bars = make_bars(["600000.SH"], 10)
        self.portfolio.apply_fill(
            Fill("b1", "600000.SH", S.BUY, date(2024, 1, 2), 200, 10.0, 5.0, 0.0, 0.02, 0.0)
        )
        # 未调用 on_new_trading_day，locked_shares 仍为 200。
        decision = self.broker.execute(
            _order(side=OrderSide.SELL, quantity=100), _bar(bars, 2), self.portfolio
        )
        assert decision.status == OrderStatus.REJECTED
        assert decision.reject_reason == RejectReason.T_PLUS_ONE

    def test_slippage_applied(self):
        broker = Broker(CostModel(slippage_rate=0.01))
        bars = make_bars(["600000.SH"], 10)
        bar = _bar(bars, 5)
        decision = broker.execute(_order(), bar, self.portfolio)
        assert decision.fill.price == pytest.approx(float(bar["open"]) * 1.01)
        assert decision.fill.slippage != 0.0

    def test_fill_applied_to_portfolio(self):
        bars = make_bars(["600000.SH"], 10)
        decision = self.broker.execute(_order(), _bar(bars, 5), self.portfolio)
        self.portfolio.apply_fill(decision.fill)
        assert self.portfolio.positions["600000.SH"].shares == 100

    def test_fill_is_capped_by_volume_participation(self):
        broker = Broker(CostModel(max_volume_participation=0.10))
        bars = make_bars(["600000.SH"], 2, volume=20_000)

        decision = broker.execute(
            _order(quantity=10_000), _bar(bars, 0), self.portfolio
        )

        assert decision.status == OrderStatus.FILLED
        assert decision.fill.quantity == 2_000
        assert decision.remaining_quantity == 8_000
