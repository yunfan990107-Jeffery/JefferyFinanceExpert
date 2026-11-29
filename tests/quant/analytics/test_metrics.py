"""metrics.py：已知答案样本与交易配对。"""
from __future__ import annotations

from datetime import date

import numpy as np
import pandas as pd
import pytest

from core.quant.analytics.metrics import (
    build_trade_episodes,
    build_trades,
    compute_metrics,
    reject_reason_counts,
)
from core.quant.contracts import (
    Fill,
    OrderDecision,
    OrderSide,
    OrderStatus,
    RejectReason,
)
from core.quant.engine.corporate_actions import CorporateActionEvent


def _fill(order_id, ts_code, side, trade_date, quantity, price, fees=0.0):
    return Fill(
        order_id=order_id,
        ts_code=ts_code,
        side=side,
        trade_date=trade_date,
        quantity=quantity,
        price=price,
        commission=fees,
        stamp_duty=0.0,
        transfer_fee=0.0,
        slippage=0.0,
    )


def _equity_df(values):
    dates = pd.date_range("2024-01-01", periods=len(values), freq="B")
    df = pd.DataFrame({"equity": values}, index=dates)
    df["market_value"] = 0.0
    return df


class TestBuildTrades:
    def test_fifo_pairing(self):
        fills = [
            _fill("b1", "600000.SH", OrderSide.BUY, date(2024, 1, 2), 100, 10.0),
            _fill("b2", "600000.SH", OrderSide.BUY, date(2024, 1, 3), 100, 12.0),
            _fill("s1", "600000.SH", OrderSide.SELL, date(2024, 1, 5), 150, 15.0),
        ]
        trades = build_trades(fills)
        assert len(trades) == 2
        # 第一笔：100 股 @10 → @15。
        assert trades[0].entry_price == 10.0
        assert trades[0].quantity == 100
        assert trades[0].gross_pnl == pytest.approx(500.0)
        # 第二笔：剩余 50 股来自 @12 的批次。
        assert trades[1].entry_price == 12.0
        assert trades[1].quantity == 50
        assert trades[1].gross_pnl == pytest.approx(150.0)

    def test_holding_days(self):
        fills = [
            _fill("b1", "600000.SH", OrderSide.BUY, date(2024, 1, 2), 100, 10.0),
            _fill("s1", "600000.SH", OrderSide.SELL, date(2024, 1, 12), 100, 11.0),
        ]
        trades = build_trades(fills)
        assert trades[0].holding_days == 10

    def test_net_pnl_includes_fees(self):
        fills = [
            _fill("b1", "600000.SH", OrderSide.BUY, date(2024, 1, 2), 100, 10.0, fees=5.0),
            _fill("s1", "600000.SH", OrderSide.SELL, date(2024, 1, 5), 100, 11.0, fees=5.0),
        ]
        trades = build_trades(fills)
        # gross 100，net = 100 - 5 - 5 = 90。
        assert trades[0].gross_pnl == pytest.approx(100.0)
        assert trades[0].net_pnl == pytest.approx(90.0)


class TestBuildTradeEpisodes:
    def test_partial_exits_form_one_complete_episode(self):
        fills = [
            _fill("b1", "600000.SH", OrderSide.BUY, date(2024, 1, 2), 200, 10.0),
            _fill("s1", "600000.SH", OrderSide.SELL, date(2024, 1, 5), 100, 11.0),
            _fill("s2", "600000.SH", OrderSide.SELL, date(2024, 1, 8), 100, 9.5),
        ]

        episodes = build_trade_episodes(fills)

        assert len(episodes) == 1
        assert episodes[0].entry_date == date(2024, 1, 2)
        assert episodes[0].exit_date == date(2024, 1, 8)
        assert episodes[0].net_pnl == pytest.approx(50.0)

    def test_cash_dividend_belongs_to_the_open_episode(self):
        fills = [
            _fill("b1", "600000.SH", OrderSide.BUY, date(2024, 1, 2), 100, 10.0),
            _fill("s1", "600000.SH", OrderSide.SELL, date(2024, 6, 12), 100, 9.9),
        ]
        actions = [
            CorporateActionEvent(
                ts_code="600000.SH",
                effective_date=date(2024, 6, 10),
                cash_amount=20.0,
                stock_shares=0,
            )
        ]

        episodes = build_trade_episodes(fills, actions)

        assert episodes[0].net_pnl == pytest.approx(10.0)

    def test_stock_dividend_extends_episode_quantity_until_bonus_shares_sold(self):
        fills = [
            _fill("b1", "600000.SH", OrderSide.BUY, date(2024, 1, 2), 100, 10.0),
            _fill("s1", "600000.SH", OrderSide.SELL, date(2024, 6, 12), 100, 5.0),
            _fill("s2", "600000.SH", OrderSide.SELL, date(2024, 6, 13), 100, 5.0),
        ]
        actions = [
            CorporateActionEvent(
                ts_code="600000.SH",
                effective_date=date(2024, 6, 10),
                cash_amount=0.0,
                stock_shares=100,
            )
        ]

        episodes = build_trade_episodes(fills, actions)

        assert len(episodes) == 1
        assert episodes[0].exit_date == date(2024, 6, 13)
        assert episodes[0].net_pnl == pytest.approx(0.0)


class TestComputeMetrics:
    def test_flat_equity_no_return(self):
        df = _equity_df([100_000.0] * 20)
        metrics = compute_metrics(df, [])
        assert metrics["total_return"] == pytest.approx(0.0)
        assert metrics["annualized_return"] == pytest.approx(0.0)
        assert metrics["max_drawdown"] == pytest.approx(0.0)
        assert metrics["trade_count"] == 0.0

    def test_positive_return_metrics(self):
        values = [100_000.0 * (1.001**i) for i in range(100)]
        df = _equity_df(values)
        metrics = compute_metrics(df, [])
        assert metrics["total_return"] > 0
        assert metrics["annualized_return"] > 0
        assert metrics["sharpe"] > 0
        assert metrics["max_drawdown"] == pytest.approx(0.0)

    def test_drawdown_captured(self):
        values = [100.0, 110.0, 90.0, 95.0, 120.0]
        df = _equity_df(values)
        metrics = compute_metrics(df, [])
        assert metrics["max_drawdown"] == pytest.approx((110.0 - 90.0) / 110.0)

    def test_win_rate_and_confidence(self):
        df = _equity_df([100_000.0] * 10)
        fills = []
        # 6 胜 4 负。
        for i in range(10):
            pnl_sign = 1 if i < 6 else -1
            entry = 10.0
            exit_ = entry * (1.1 if pnl_sign > 0 else 0.9)
            code = f"{600000 + i}.SH"
            fills.append(_fill(f"b{i}", code, OrderSide.BUY, date(2024, 1, 2), 100, entry))
            fills.append(_fill(f"s{i}", code, OrderSide.SELL, date(2024, 1, 5), 100, exit_))
        metrics = compute_metrics(df, fills)
        assert metrics["trade_count"] == 10.0
        assert metrics["episode_count"] == 10.0
        assert metrics["lot_fragment_count"] == 10.0
        assert metrics["win_rate"] == pytest.approx(0.6)
        # Wilson 下界应低于点估计。
        assert metrics["win_rate_lower_bound"] < 0.6
        assert metrics["profit_factor"] > 1.0

    def test_reject_reasons(self):
        filled = Fill(
            order_id="f1",
            ts_code="600000.SH",
            side=OrderSide.BUY,
            trade_date=date(2024, 1, 2),
            quantity=100,
            price=10.0,
            commission=5.0,
            stamp_duty=0.0,
            transfer_fee=0.0,
            slippage=0.0,
        )
        decisions = [
            OrderDecision(status=OrderStatus.REJECTED, reject_reason=RejectReason.SUSPENDED),
            OrderDecision(status=OrderStatus.REJECTED, reject_reason=RejectReason.T_PLUS_ONE),
            OrderDecision(status=OrderStatus.REJECTED, reject_reason=RejectReason.SUSPENDED),
            OrderDecision(status=OrderStatus.FILLED, fill=filled),
        ]
        counts = reject_reason_counts(decisions)
        assert counts == {"suspended": 2, "t_plus_one": 1}
        df = _equity_df([100_000.0] * 5)
        metrics = compute_metrics(df, [], decisions=decisions)
        assert metrics["rejected_orders"] == 3.0

    def test_benchmark_excess_return(self):
        equity = [100.0 * (1.01**i) for i in range(30)]
        benchmark = [100.0 * (1.005**i) for i in range(30)]
        df = _equity_df(equity)
        bench_series = pd.Series(benchmark, index=df.index)
        metrics = compute_metrics(df, [], benchmark=bench_series)
        assert metrics["excess_return"] > 0
        assert "information_ratio" in metrics

    def test_benchmark_aligns_python_dates_with_timestamp_index(self):
        equity = [100.0 * (1.01**i) for i in range(30)]
        benchmark = [100.0 * (1.005**i) for i in range(30)]
        df = _equity_df(equity)
        df.index = pd.Index(index.date() for index in df.index)
        bench_series = pd.Series(
            benchmark,
            index=pd.date_range("2024-01-01", periods=30, freq="B"),
        )

        metrics = compute_metrics(df, [], benchmark=bench_series)

        assert np.isfinite(metrics["excess_return"])
        assert metrics["excess_return"] > 0

        ranged = df.reset_index(names="trade_date")
        ranged_metrics = compute_metrics(ranged, [], benchmark=bench_series)
        assert ranged_metrics["excess_return"] == pytest.approx(
            metrics["excess_return"]
        )

    def test_max_concurrent_positions_accounts_for_bonus_shares(self):
        df = _equity_df([100_000.0] * 10)
        fills = [
            _fill("b1", "600000.SH", OrderSide.BUY, date(2024, 1, 2), 100, 10.0),
            _fill("s1", "600000.SH", OrderSide.SELL, date(2024, 6, 12), 200, 5.0),
            _fill("b2", "000001.SZ", OrderSide.BUY, date(2024, 6, 13), 100, 10.0),
        ]
        actions = [
            CorporateActionEvent(
                ts_code="600000.SH",
                effective_date=date(2024, 6, 10),
                cash_amount=0.0,
                stock_shares=100,
            )
        ]

        metrics = compute_metrics(df, fills, corporate_actions=actions)

        assert metrics["max_concurrent_positions"] == 1.0
