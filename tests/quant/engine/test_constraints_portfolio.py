"""constraints.py 与 portfolio.py：约束检查、T+1、组合账户。"""
from __future__ import annotations

from datetime import date

import pytest

from core.quant.contracts import OrderSide, RejectReason
from core.quant.engine.constraints import (
    check_bar_quality,
    check_tradability,
    sellable_shares,
)
from core.quant.engine.portfolio import Portfolio, Position

from tests.quant.engine.conftest import make_bars, set_cell


def _bar(bars, day_index, ts_code="600000.SH"):
    row = bars[(bars["ts_code"] == ts_code)].iloc[day_index]
    return row


class TestCheckBarQuality:
    def test_finite_prices_ok(self, bars):
        assert check_bar_quality(_bar(bars, 5)) is None

    def test_nan_price_rejected(self, bars):
        bad = _bar(bars, 5).copy()
        bad["close"] = float("nan")
        assert check_bar_quality(bad) == RejectReason.DATA_QUALITY


class TestCheckTradability:
    def test_normal_buy_passes(self, bars):
        assert (
            check_tradability(OrderSide.BUY, _bar(bars, 5), quantity=100)
            is None
        )

    def test_invalid_lot(self, bars):
        assert (
            check_tradability(OrderSide.BUY, _bar(bars, 5), quantity=150)
            == RejectReason.INVALID_LOT
        )

    def test_suspended(self, bars):
        bars = set_cell(bars, "600000.SH", 5, is_suspended=True, is_tradable=False)
        assert (
            check_tradability(OrderSide.BUY, _bar(bars, 5), quantity=100)
            == RejectReason.SUSPENDED
        )

    def test_buy_at_limit_up_locked(self):
        bars = make_bars(["600000.SH"], 10)
        bars = set_cell(bars, "600000.SH", 5, open=11.0, close=11.0, up_limit=11.0)
        assert (
            check_tradability(OrderSide.BUY, _bar(bars, 5), quantity=100)
            == RejectReason.LIMIT_LOCKED
        )

    def test_sell_at_limit_down_locked(self):
        bars = make_bars(["600000.SH"], 10)
        bars = set_cell(bars, "600000.SH", 5, open=9.0, close=9.0, down_limit=9.0)
        assert (
            check_tradability(OrderSide.SELL, _bar(bars, 5), quantity=100)
            == RejectReason.LIMIT_LOCKED
        )

    def test_entry_ineligible_rejects_buy_not_sell(self):
        bars = set_cell(bars := make_bars(["600000.SH"], 10), "600000.SH", 5, is_entry_eligible=False)
        assert (
            check_tradability(OrderSide.BUY, _bar(bars, 5), quantity=100)
            == RejectReason.UNIVERSE_INELIGIBLE
        )
        # 风险退出卖出不受入场资质限制（persistent=True）。
        assert (
            check_tradability(
                OrderSide.SELL, _bar(bars, 5), quantity=100, persistent=True
            )
            is None
        )

    def test_sellable_shares(self):
        assert sellable_shares(500, 200) == 300
        assert sellable_shares(200, 500) == 0


class TestPortfolio:
    def test_buy_and_equity(self):
        portfolio = Portfolio(initial_capital=100_000)
        from core.quant.contracts import Fill, OrderSide as S

        fill = Fill(
            order_id="o1",
            ts_code="600000.SH",
            side=S.BUY,
            trade_date=date(2024, 1, 2),
            quantity=100,
            price=10.0,
            commission=5.0,
            stamp_duty=0.0,
            transfer_fee=0.01,
            slippage=0.0,
        )
        portfolio.apply_fill(fill)
        assert portfolio.cash == pytest.approx(100_000 - 1000 - 5.01)
        assert portfolio.positions["600000.SH"].shares == 100
        assert portfolio.positions["600000.SH"].locked_shares == 100
        assert portfolio.equity({"600000.SH": 11.0}) == pytest.approx(
            portfolio.cash + 1100.0
        )

    def test_new_day_unlocks_t_plus_one(self):
        portfolio = Portfolio(initial_capital=100_000)
        position = Position(shares=100, cost_amount=1000.0, locked_shares=100)
        portfolio.positions["600000.SH"] = position
        portfolio.on_new_trading_day(date(2024, 1, 3))
        assert position.locked_shares == 0

    def test_sell_reduces_position_and_cost(self):
        from core.quant.contracts import Fill, OrderSide as S

        portfolio = Portfolio(initial_capital=100_000)
        portfolio.apply_fill(
            Fill("b1", "600000.SH", S.BUY, date(2024, 1, 2), 200, 10.0, 5.0, 0.0, 0.02, 0.0)
        )
        portfolio.on_new_trading_day(date(2024, 1, 3))
        portfolio.apply_fill(
            Fill("s1", "600000.SH", S.SELL, date(2024, 1, 3), 100, 11.0, 5.0, 0.55, 0.01, 0.0)
        )
        position = portfolio.positions["600000.SH"]
        assert position.shares == 100
        # 剩余 100 股，成本按平均成本缩半。
        assert position.average_cost == pytest.approx((2000.0 + 5.02) / 200)

    def test_sell_exceeding_position_rejected(self):
        from core.quant.contracts import Fill, OrderSide as S

        portfolio = Portfolio(initial_capital=100_000)
        portfolio.apply_fill(
            Fill("b1", "600000.SH", S.BUY, date(2024, 1, 2), 100, 10.0, 5.0, 0.0, 0.01, 0.0)
        )
        portfolio.on_new_trading_day(date(2024, 1, 3))
        with pytest.raises(ValueError):
            portfolio.apply_fill(
                Fill("s1", "600000.SH", S.SELL, date(2024, 1, 3), 200, 11.0, 5.0, 0.55, 0.01, 0.0)
            )
