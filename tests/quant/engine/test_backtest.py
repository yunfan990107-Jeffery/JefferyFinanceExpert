"""backtest.py：时间推进、订单生命周期与 3 股 60 日端到端集成。"""
from __future__ import annotations

from datetime import date
from datetime import timedelta

import pandas as pd
import pytest

from core.quant.contracts import OrderRequest, OrderSide, OrderStatus, RejectReason
from core.quant.engine.backtest import BacktestEngine
from core.quant.engine.costs import CostModel
from tests.quant.engine.conftest import make_bars, set_cell, trading_dates


def _entry_provider(buy_date: date, code="600000.SH", qty=100):
    def provider(trade_date, portfolio, market):
        if trade_date == buy_date:
            return [
                OrderRequest(
                    order_id=f"e-{trade_date}",
                    ts_code=code,
                    side=OrderSide.BUY,
                    signal_date=trade_date,
                    target_date=trade_date,
                    quantity=qty,
                    persistent=False,
                )
            ]
        return []

    return provider


class TestEngineLifecycle:
    def test_market_view_build_avoids_dataframe_iterrows(self, monkeypatch):
        bars = make_bars(["600000.SH", "000001.SZ"], 10)

        def fail_iterrows(*args, **kwargs):
            raise AssertionError("MarketView must not materialize every bar via iterrows")

        monkeypatch.setattr(pd.DataFrame, "iterrows", fail_iterrows)

        engine = BacktestEngine(bars, 1_000_000)

        first_date = bars["trade_date"].min()
        assert engine.market.bar(first_date, "600000.SH")["ts_code"] == "600000.SH"
        assert set(engine.market.close_prices(first_date)) == {
            "600000.SH",
            "000001.SZ",
        }

    def test_signal_at_t_fills_at_t_plus_one(self):
        bars = make_bars(["600000.SH"], 30)
        buy_date = bars["trade_date"].unique()[5]
        engine = BacktestEngine(bars, 1_000_000)
        result = engine.run(_entry_provider(buy_date))

        fills = result.fills
        assert len(fills) == 1
        # 信号在 buy_date（索引 5）收盘生成，撮合在下一交易日（索引 6）。
        expected_fill_date = bars["trade_date"].unique()[6]
        assert fills[0].trade_date == expected_fill_date

    def test_same_close_order_fills_on_signal_date(self):
        bars = make_bars(["600000.SH"], 30)
        buy_date = bars["trade_date"].unique()[5]

        def provider(trade_date, portfolio, market):
            if trade_date != buy_date:
                return []
            return [
                OrderRequest(
                    order_id="same-close-entry",
                    ts_code="600000.SH",
                    side=OrderSide.BUY,
                    signal_date=trade_date,
                    target_date=trade_date,
                    quantity=100,
                    price_field="close",
                )
            ]

        result = BacktestEngine(bars, 1_000_000).run(provider)
        assert len(result.fills) == 1
        assert result.fills[0].trade_date == buy_date
        signal_bar = bars.loc[
            (bars["ts_code"] == "600000.SH")
            & (bars["trade_date"] == buy_date)
        ].iloc[0]
        assert result.fills[0].price == pytest.approx(signal_bar["close"])

    def test_same_close_fill_is_reflected_in_that_days_equity(self):
        bars = make_bars(["600000.SH"], 30)
        buy_date = bars["trade_date"].unique()[5]
        result = BacktestEngine(bars, 1_000_000).run(
            lambda trade_date, portfolio, market: [
                OrderRequest(
                    order_id="same-close-entry",
                    ts_code="600000.SH",
                    side=OrderSide.BUY,
                    signal_date=trade_date,
                    target_date=trade_date,
                    quantity=100,
                    price_field="close",
                )
            ] if trade_date == buy_date else []
        )
        row = result.equity_curve.loc[
            result.equity_curve["trade_date"] == buy_date
        ].iloc[0]
        assert row["cash"] < 1_000_000

    def test_continuous_price_basis_avoids_false_corporate_action_loss(self):
        bars = make_bars(["600000.SH"], 5)
        dates = bars["trade_date"].unique()
        bars.loc[bars["trade_date"] >= dates[2], ["open", "high", "low", "close"]] /= 2.0
        bars["continuous_open"] = bars["open"]
        bars["continuous_close"] = 10.0

        def provider(trade_date, portfolio, market):
            if trade_date != dates[1]:
                return []
            return [
                OrderRequest(
                    order_id="adjusted-entry",
                    ts_code="600000.SH",
                    side=OrderSide.BUY,
                    signal_date=trade_date,
                    target_date=trade_date,
                    quantity=100,
                    price_field="continuous_close",
                )
            ]

        result = BacktestEngine(
            bars, 1_000_000, valuation_field="continuous_close"
        ).run(provider)
        before = result.equity_curve.loc[
            result.equity_curve["trade_date"] == dates[1], "equity"
        ].iloc[0]
        after = result.equity_curve.loc[
            result.equity_curve["trade_date"] == dates[2], "equity"
        ].iloc[0]
        assert after == pytest.approx(before)

    def test_raw_price_account_stays_continuous_through_stock_dividend(self):
        from core.quant.engine.corporate_actions import CorporateActionBook

        bars = make_bars(["600000.SH"], 5)
        dates = list(bars["trade_date"].unique())
        ex_mask = bars["trade_date"] >= dates[2]
        bars.loc[ex_mask, ["open", "high", "low", "close"]] /= 2.0
        actions = pd.DataFrame(
            [
                {
                    "ts_code": "600000.SH",
                    "record_date": dates[1],
                    "ex_date": dates[2],
                    "pay_date": dates[2],
                    "div_listdate": dates[3],
                    "cash_div": 0.0,
                    "cash_div_tax": 0.0,
                    "stk_div": 1.0,
                    "stk_bo_rate": 0.0,
                    "stk_co_rate": 0.0,
                }
            ]
        )
        zero_costs = CostModel(
            commission_rate=0,
            min_commission=0,
            stamp_duty_rate=0,
            transfer_fee_rate=0,
        )
        result = BacktestEngine(
            bars,
            1_000_000,
            zero_costs,
            corporate_actions=CorporateActionBook(actions),
        ).run(_entry_provider(dates[0]))

        before = result.equity_curve.loc[
            result.equity_curve["trade_date"] == dates[1], "equity"
        ].iloc[0]
        after = result.equity_curve.loc[
            result.equity_curve["trade_date"] == dates[2], "equity"
        ].iloc[0]
        assert after == pytest.approx(before)

    def test_suspended_position_keeps_last_close_for_daily_valuation(self):
        bars = make_bars(["600000.SH", "000001.SZ"], 5)
        dates = list(bars["trade_date"].unique())
        held = bars["ts_code"].eq("600000.SH")
        bars.loc[held, ["open", "high", "low", "close"]] = 10.0
        bars = bars.loc[
            ~(
                bars["ts_code"].eq("600000.SH")
                & bars["trade_date"].eq(dates[2])
            )
        ].copy()
        zero_costs = CostModel(
            commission_rate=0,
            min_commission=0,
            stamp_duty_rate=0,
            transfer_fee_rate=0,
        )

        result = BacktestEngine(bars, 1_000_000, zero_costs).run(
            _entry_provider(dates[0])
        )

        before = result.equity_curve.loc[
            result.equity_curve["trade_date"] == dates[1], "equity"
        ].iloc[0]
        suspended = result.equity_curve.loc[
            result.equity_curve["trade_date"] == dates[2], "equity"
        ].iloc[0]
        assert suspended == pytest.approx(before)

    def test_equity_curve_length_matches_trading_days(self):
        bars = make_bars(["600000.SH", "000001.SZ"], 40)
        engine = BacktestEngine(bars, 1_000_000)
        result = engine.run(lambda d, p, m: [])
        assert len(result.equity_curve) == 41
        assert result.equity_curve["trade_date"].iloc[0] == (
            bars["trade_date"].min() - timedelta(days=1)
        )
        assert result.equity_curve["equity"].iloc[0] == pytest.approx(1_000_000)

    def test_ordinary_entry_expires_if_unfilled(self):
        # 买入日次日停牌 → 普通入场当日未成交即失效，不留到再下一日。
        bars = make_bars(["600000.SH"], 30)
        dates = bars["trade_date"].unique()
        buy_date = dates[5]
        # 次日（索引 6）停牌。
        bars = set_cell(
            bars, "600000.SH", 6, is_suspended=True, is_tradable=False
        )
        engine = BacktestEngine(bars, 1_000_000)
        result = engine.run(_entry_provider(buy_date))
        assert len(result.fills) == 0
        # 停牌日的拒单被记录为 SUSPENDED。
        assert any(
            d.reject_reason == RejectReason.SUSPENDED for d in result.decisions
        )

    def test_persistent_exit_waits_for_sellable_day(self):
        # 风险退出订单在跌停锁死日保持待卖，直到首个可卖交易日成交。
        bars = make_bars(["600000.SH"], 30)
        dates = bars["trade_date"].unique()
        buy_date = dates[2]

        def provider(trade_date, portfolio, market):
            if trade_date == buy_date:
                return [
                    OrderRequest(
                        order_id="e1",
                        ts_code="600000.SH",
                        side=OrderSide.BUY,
                        signal_date=trade_date,
                        target_date=trade_date,
                        quantity=100,
                        persistent=False,
                    )
                ]
            # 买入成交后（持仓 >0），在第 8 日生成风险退出，次日跌停锁死。
            pos = portfolio.positions.get("600000.SH")
            if trade_date == dates[8] and pos is not None and pos.shares > 0:
                return [
                    OrderRequest(
                        order_id="x1",
                        ts_code="600000.SH",
                        side=OrderSide.SELL,
                        signal_date=trade_date,
                        target_date=trade_date,
                        quantity=100,
                        persistent=True,
                    )
                ]
            return []

        # 第 9 日（退出订单的撮合日）跌停锁死，第 10 日可卖。
        bars = set_cell(bars, "600000.SH", 9, open=9.0, close=9.0, down_limit=9.0)
        engine = BacktestEngine(bars, 1_000_000)
        result = engine.run(provider)

        sells = [f for f in result.fills if f.side == OrderSide.SELL]
        assert len(sells) == 1
        # 退出在首个允许卖出的交易日成交（第 10 日之后）。
        assert sells[0].trade_date >= dates[9]
        # 存在一次 LIMIT_LOCKED 拒单（第 9 日）。
        assert any(
            d.reject_reason == RejectReason.LIMIT_LOCKED for d in result.decisions
        )

    def test_persistent_exit_keeps_volume_capped_remainder(self):
        bars = make_bars(["600000.SH"], 10, volume=3_000)
        dates = list(bars["trade_date"].unique())
        bars.loc[bars["trade_date"] >= dates[3], "volume_shares"] = 1_000

        def provider(trade_date, portfolio, market):
            if trade_date == dates[0]:
                return [
                    OrderRequest(
                        "buy-300",
                        "600000.SH",
                        OrderSide.BUY,
                        trade_date,
                        trade_date,
                        300,
                    )
                ]
            if trade_date == dates[2]:
                return [
                    OrderRequest(
                        "sell-300",
                        "600000.SH",
                        OrderSide.SELL,
                        trade_date,
                        trade_date,
                        300,
                        persistent=True,
                    )
                ]
            return []

        result = BacktestEngine(
            bars,
            1_000_000,
            CostModel(max_volume_participation=0.10),
        ).run(provider)

        sells = [fill for fill in result.fills if fill.side == OrderSide.SELL]
        assert [fill.quantity for fill in sells] == [100, 100, 100]
        assert [fill.trade_date for fill in sells] == dates[3:6]


class TestDeterministic:
    def test_repeated_runs_identical(self):
        bars = make_bars(["600000.SH"], 30)
        buy_date = bars["trade_date"].unique()[3]
        engine = BacktestEngine(bars, 1_000_000)
        first = engine.run(_entry_provider(buy_date))
        second = engine.run(_entry_provider(buy_date))
        assert first.equity_curve["equity"].tolist() == second.equity_curve["equity"].tolist()
        assert len(first.fills) == len(second.fills)


class TestThreeStockSixtyDayIntegration:
    """设计书 §14.3：人工构造 3 只股票、60 个交易日跑通完整交易流水。"""

    def test_full_flow(self):
        codes = ["600000.SH", "000001.SZ", "600519.SH"]
        bars = make_bars(codes, 60)
        dates = bars["trade_date"].unique()

        # 三只股票在三个不同日期产生买入信号；第 55 日统一风险退出。
        buy_schedule = {
            codes[0]: dates[3],
            codes[1]: dates[10],
            codes[2]: dates[20],
        }

        def provider(trade_date, portfolio, market):
            orders = []
            for code, buy_date in buy_schedule.items():
                if trade_date == buy_date:
                    orders.append(
                        OrderRequest(
                            order_id=f"e-{code}",
                            ts_code=code,
                            side=OrderSide.BUY,
                            signal_date=trade_date,
                            target_date=trade_date,
                            quantity=100,
                            persistent=False,
                        )
                    )
            if trade_date == dates[55]:
                for code, position in portfolio.positions.items():
                    if position.shares > 0:
                        orders.append(
                            OrderRequest(
                                order_id=f"x-{code}",
                                ts_code=code,
                                side=OrderSide.SELL,
                                signal_date=trade_date,
                                target_date=trade_date,
                                quantity=position.shares,
                                persistent=True,
                            )
                        )
            return orders

        engine = BacktestEngine(bars, 1_000_000, CostModel())
        result = engine.run(provider)

        buys = [f for f in result.fills if f.side == OrderSide.BUY]
        sells = [f for f in result.fills if f.side == OrderSide.SELL]
        assert len(buys) == 3
        assert len(sells) == 3
        # 三只股票都完整买入并卖出。
        assert {f.ts_code for f in buys} == set(codes)
        assert {f.ts_code for f in sells} == set(codes)
        # 净值曲线覆盖全部 60 个交易日。
        assert len(result.equity_curve) == 61
        # 最终空仓（全部卖出）。
        assert result.final_portfolio.position_summary() == []
        assert all(
            p.shares == 0 for p in result.final_portfolio.positions.values()
        )
        assert len(result.orders) == 6
