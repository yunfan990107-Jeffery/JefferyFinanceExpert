"""收益、风险与交易统计指标。

输入净值曲线与成交记录，输出纯数值指标字典。所有统计为确定性纯函数，
不访问数据库、网络或系统时间。交易配对按 ``ts_code`` 分组、按成交时间
FIFO 撮合，已平仓交易计入统计，未平仓持仓不计入胜率/盈亏比。

指标口径（设计书 §10）：
- 年化按 ``trading_days_per_year`` 个交易日折算。
- 胜率置信下界采用 Wilson 区间 95% 双侧下界。
- 持有期按自然日天数计。
"""
from __future__ import annotations

from collections import defaultdict, deque
from dataclasses import dataclass
from datetime import date

import numpy as np
import pandas as pd

from core.quant.contracts import Fill, OrderDecision, OrderSide, OrderStatus
from core.quant.engine.corporate_actions import CorporateActionEvent

#: 胜率置信下界使用的 Wilson 区间 Z 值（95% 双侧）。
_WILSON_Z = 1.96


@dataclass(frozen=True)
class Trade:
    """一笔已平仓的往返交易。"""

    ts_code: str
    entry_date: date
    exit_date: date
    quantity: int
    entry_price: float  # 不含费
    exit_price: float  # 不含费
    gross_pnl: float
    net_pnl: float  # 含费用
    holding_days: int


@dataclass(frozen=True)
class TradeEpisode:
    """同一股票从空仓到再次归零的一次完整持仓周期。"""

    ts_code: str
    entry_date: date
    exit_date: date
    quantity_bought: int
    quantity_sold: int
    average_entry_price: float
    average_exit_price: float
    gross_pnl: float
    net_pnl: float
    holding_days: int


def build_trades(fills: list[Fill]) -> list[Trade]:
    """按证券、时间顺序 FIFO 配对买入/卖出为已平仓交易。"""
    lots: dict[str, deque] = defaultdict(deque)
    trades: list[Trade] = []

    for fill in sorted(fills, key=lambda f: (f.ts_code, f.trade_date)):
        fees = fill.commission + fill.stamp_duty + fill.transfer_fee
        if fill.side == OrderSide.BUY:
            unit_cost = fill.price + fees / fill.quantity
            lots[fill.ts_code].append(
                (fill.trade_date, fill.price, unit_cost, fill.quantity)
            )
            continue

        unit_proceeds = fill.price - fees / fill.quantity
        remaining = fill.quantity
        while remaining > 0 and lots[fill.ts_code]:
            entry_date, entry_price, unit_cost, entry_qty = lots[fill.ts_code][0]
            matched = min(remaining, entry_qty)
            gross_pnl = (fill.price - entry_price) * matched
            net_pnl = (unit_proceeds - unit_cost) * matched
            trades.append(
                Trade(
                    ts_code=fill.ts_code,
                    entry_date=entry_date,
                    exit_date=fill.trade_date,
                    quantity=matched,
                    entry_price=entry_price,
                    exit_price=fill.price,
                    gross_pnl=gross_pnl,
                    net_pnl=net_pnl,
                    holding_days=(fill.trade_date - entry_date).days,
                )
            )
            remaining -= matched
            if matched == entry_qty:
                lots[fill.ts_code].popleft()
            else:
                lots[fill.ts_code][0] = (
                    entry_date,
                    entry_price,
                    unit_cost,
                    entry_qty - matched,
                )

    return trades


def build_trade_episodes(
    fills: list[Fill],
    corporate_actions: list[CorporateActionEvent] | None = None,
) -> list[TradeEpisode]:
    """按从零持仓到重新归零聚合完整交易，合并全部分批退出。"""
    states: dict[str, dict[str, float | int | date]] = {}
    episodes: list[TradeEpisode] = []
    timeline: list[tuple[date, int, int, Fill | CorporateActionEvent]] = []
    timeline.extend(
        (event.effective_date, 0, index, event)
        for index, event in enumerate(corporate_actions or [])
    )
    timeline.extend(
        (fill.trade_date, 1, index, fill)
        for index, fill in enumerate(fills)
    )
    for _, _, _, item in sorted(timeline, key=lambda row: row[:3]):
        if isinstance(item, CorporateActionEvent):
            state = states.get(item.ts_code)
            if state is not None:
                state["open_quantity"] = (
                    int(state["open_quantity"]) + item.stock_shares
                )
                state["gross_cashflow"] = (
                    float(state["gross_cashflow"]) + item.cash_amount
                )
                state["net_cashflow"] = (
                    float(state["net_cashflow"]) + item.cash_amount
                )
            continue

        fill = item
        fees = fill.commission + fill.stamp_duty + fill.transfer_fee
        state = states.get(fill.ts_code)
        if fill.side == OrderSide.BUY:
            if state is None:
                state = {
                    "entry_date": fill.trade_date,
                    "open_quantity": 0,
                    "quantity_bought": 0,
                    "quantity_sold": 0,
                    "buy_notional": 0.0,
                    "sell_notional": 0.0,
                    "gross_cashflow": 0.0,
                    "net_cashflow": 0.0,
                }
                states[fill.ts_code] = state
            state["open_quantity"] = int(state["open_quantity"]) + fill.quantity
            state["quantity_bought"] = int(state["quantity_bought"]) + fill.quantity
            state["buy_notional"] = float(state["buy_notional"]) + fill.price * fill.quantity
            state["gross_cashflow"] = float(state["gross_cashflow"]) - fill.price * fill.quantity
            state["net_cashflow"] = float(state["net_cashflow"]) - fill.price * fill.quantity - fees
            continue

        if state is None:
            continue
        open_before = int(state["open_quantity"])
        state["quantity_sold"] = int(state["quantity_sold"]) + fill.quantity
        state["sell_notional"] = float(state["sell_notional"]) + fill.price * fill.quantity
        state["gross_cashflow"] = float(state["gross_cashflow"]) + fill.price * fill.quantity
        state["net_cashflow"] = float(state["net_cashflow"]) + fill.price * fill.quantity - fees
        state["open_quantity"] = max(open_before - fill.quantity, 0)
        if fill.quantity < open_before:
            continue

        bought = int(state["quantity_bought"])
        sold = int(state["quantity_sold"])
        entry_date = state["entry_date"]
        assert isinstance(entry_date, date)
        episodes.append(
            TradeEpisode(
                ts_code=fill.ts_code,
                entry_date=entry_date,
                exit_date=fill.trade_date,
                quantity_bought=bought,
                quantity_sold=sold,
                average_entry_price=float(state["buy_notional"]) / bought,
                average_exit_price=float(state["sell_notional"]) / sold,
                gross_pnl=float(state["gross_cashflow"]),
                net_pnl=float(state["net_cashflow"]),
                holding_days=(fill.trade_date - entry_date).days,
            )
        )
        del states[fill.ts_code]
    return episodes


def _drawdown(equity: np.ndarray) -> tuple[float, int]:
    """最大回撤（正数）与回撤持续时间（交易日数）。"""
    peak = np.maximum.accumulate(equity)
    drawdown = (peak - equity) / peak
    max_dd = float(drawdown.max()) if len(drawdown) else 0.0
    # 回撤持续时间：从首次跌破峰值到恢复峰值的最大交易日跨度。
    duration = 0
    current = 0
    underwater = False
    for value in drawdown:
        if value > 0:
            if not underwater:
                underwater = True
                current = 1
            else:
                current += 1
        else:
            if underwater:
                current += 1
                if float(value) == 0.0:
                    duration = max(duration, current)
                    underwater = False
            else:
                current = 0
    return max_dd, duration


def compute_metrics(
    equity_df: pd.DataFrame,
    fills: list[Fill],
    *,
    decisions: list[OrderDecision] | None = None,
    benchmark: pd.Series | None = None,
    corporate_actions: list[CorporateActionEvent] | None = None,
    trading_days_per_year: int = 252,
) -> dict[str, float]:
    """由净值曲线与成交记录计算标准指标字典。

    ``equity_df`` 按时间升序、index 为 trade_date，须含 ``equity`` 列；
    含 ``market_value`` 列时计算资金利用率。``decisions`` 用于统计拒单。
    """
    equity = equity_df["equity"].astype(float).to_numpy()
    if len(equity) < 2:
        raise ValueError("equity curve needs at least 2 points")

    initial = float(equity[0])
    final = float(equity[-1])
    total_return = final / initial - 1.0 if initial > 0 else 0.0
    n_days = len(equity) - 1
    annualized_return = (
        (1.0 + total_return) ** (trading_days_per_year / n_days) - 1.0
        if total_return > -1.0
        else -1.0
    )

    returns = np.diff(equity) / equity[:-1]
    returns = returns[np.isfinite(returns)]
    annualized_vol = float(returns.std(ddof=1)) * np.sqrt(trading_days_per_year) if len(returns) > 1 else 0.0

    excess_daily = returns - 0.0
    sharpe = (
        float(returns.mean() / returns.std(ddof=1)) * np.sqrt(trading_days_per_year)
        if len(returns) > 1 and returns.std(ddof=1) > 0
        else 0.0
    )

    downside = returns[returns < 0]
    downside_dev = float(np.sqrt(np.mean(downside**2))) if len(downside) else 0.0
    sortino = (
        float(returns.mean()) / downside_dev * np.sqrt(trading_days_per_year)
        if downside_dev > 0
        else 0.0
    )

    max_dd, dd_duration = _drawdown(equity)
    calmar = (
        annualized_return / max_dd if max_dd > 0 else (annualized_return if annualized_return > 0 else 0.0)
    )

    trade_fragments = build_trades(fills)
    episodes = build_trade_episodes(fills, corporate_actions)
    stats = _episode_stats(episodes, len(trade_fragments))

    metrics: dict[str, float] = {
        "total_return": total_return,
        "annualized_return": annualized_return,
        "annualized_volatility": annualized_vol,
        "sharpe": sharpe,
        "sortino": sortino,
        "calmar": calmar,
        "max_drawdown": max_dd,
        "drawdown_duration_days": float(dd_duration),
        "recovery_days": float(_recovery_days(equity)),
        **stats,
        "turnover": _turnover(equity_df, fills),
        "capital_utilization": _capital_utilization(equity_df),
        "max_concurrent_positions": float(
            _max_concurrent_positions(fills, corporate_actions)
        ),
        "rejected_orders": float(_rejected_count(decisions)),
    }

    if benchmark is not None:
        metrics.update(_benchmark_metrics(equity_df, benchmark, trading_days_per_year))

    return metrics


def _episode_stats(
    episodes: list[TradeEpisode], lot_fragment_count: int
) -> dict[str, float]:
    n = len(episodes)
    if n == 0:
        return {
            "trade_count": 0.0,
            "episode_count": 0.0,
            "lot_fragment_count": float(lot_fragment_count),
            "win_rate": float("nan"),
            "win_rate_lower_bound": float("nan"),
            "profit_factor": float("nan"),
            "avg_profit_loss_ratio": float("nan"),
            "expected_trade_pnl": float("nan"),
            "avg_holding_days": float("nan"),
            "episode_win_rate": float("nan"),
            "episode_win_rate_lower_bound": float("nan"),
            "episode_profit_factor": float("nan"),
            "episode_avg_profit_loss_ratio": float("nan"),
        }

    wins = [episode.net_pnl for episode in episodes if episode.net_pnl > 0]
    losses = [episode.net_pnl for episode in episodes if episode.net_pnl <= 0]
    gross_profit = sum(wins)
    gross_loss = abs(sum(losses))

    win_rate = len(wins) / n
    avg_win = np.mean(wins) if wins else 0.0
    avg_loss = abs(np.mean(losses)) if losses else 0.0

    profit_factor = (gross_profit / gross_loss) if gross_loss > 0 else float("inf")
    profit_loss_ratio = (avg_win / avg_loss) if avg_loss > 0 else float("inf")
    lower_bound = _wilson_lower_bound(len(wins), n)
    return {
        "trade_count": float(n),
        "episode_count": float(n),
        "lot_fragment_count": float(lot_fragment_count),
        "win_rate": win_rate,
        "win_rate_lower_bound": lower_bound,
        "profit_factor": profit_factor,
        "avg_profit_loss_ratio": profit_loss_ratio,
        "expected_trade_pnl": float(np.mean([episode.net_pnl for episode in episodes])),
        "avg_holding_days": float(np.mean([episode.holding_days for episode in episodes])),
        "episode_win_rate": win_rate,
        "episode_win_rate_lower_bound": lower_bound,
        "episode_profit_factor": profit_factor,
        "episode_avg_profit_loss_ratio": profit_loss_ratio,
    }


def _wilson_lower_bound(wins: int, n: int) -> float:
    if n == 0:
        return float("nan")
    p = wins / n
    z = _WILSON_Z
    denom = 1.0 + z * z / n
    center = (p + z * z / (2 * n)) / denom
    margin = z * np.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / denom
    return center - margin


def _recovery_days(equity: np.ndarray) -> int:
    """从历史最高点的最长恢复时间（交易日）。"""
    peak = np.maximum.accumulate(equity)
    underwater = equity < peak
    if not underwater.any():
        return 0
    max_run = 0
    run = 0
    for value in underwater:
        run = run + 1 if value else 0
        max_run = max(max_run, run)
    return max_run


def _turnover(equity_df: pd.DataFrame, fills: list[Fill]) -> float:
    avg_equity = float(equity_df["equity"].mean())
    if avg_equity <= 0:
        return 0.0
    total_notional = sum(f.price * f.quantity for f in fills)
    return total_notional / avg_equity


def _capital_utilization(equity_df: pd.DataFrame) -> float:
    if "market_value" not in equity_df.columns:
        return float("nan")
    avg_mv = float(equity_df["market_value"].mean())
    avg_equity = float(equity_df["equity"].mean())
    return avg_mv / avg_equity if avg_equity > 0 else 0.0


def _max_concurrent_positions(
    fills: list[Fill],
    corporate_actions: list[CorporateActionEvent] | None = None,
) -> int:
    holdings: dict[str, int] = defaultdict(int)
    max_positions = 0
    timeline: list[tuple[date, int, int, Fill | CorporateActionEvent]] = []
    timeline.extend(
        (event.effective_date, 0, index, event)
        for index, event in enumerate(corporate_actions or [])
    )
    timeline.extend(
        (fill.trade_date, 1, index, fill)
        for index, fill in enumerate(fills)
    )
    for _, _, _, item in sorted(timeline, key=lambda row: row[:3]):
        if isinstance(item, CorporateActionEvent):
            holdings[item.ts_code] += item.stock_shares
            continue
        delta = item.quantity if item.side == OrderSide.BUY else -item.quantity
        holdings[item.ts_code] += delta
        if holdings[item.ts_code] <= 0:
            holdings.pop(item.ts_code, None)
        max_positions = max(max_positions, len(holdings))
    return max_positions


def reject_reason_counts(
    decisions: list[OrderDecision] | None,
) -> dict[str, int]:
    """按拒单原因统计数量（停牌、涨跌停、T+1、数据质量等）。"""
    counts: dict[str, int] = defaultdict(int)
    for decision in decisions or []:
        if decision.status == OrderStatus.REJECTED and decision.reject_reason is not None:
            counts[decision.reject_reason.value] += 1
    return dict(sorted(counts.items()))


def _rejected_count(decisions: list[OrderDecision] | None) -> int:
    if decisions is None:
        return 0
    return sum(
        1
        for decision in decisions
        if decision.status == OrderStatus.REJECTED
    )


def _benchmark_metrics(
    equity_df: pd.DataFrame,
    benchmark: pd.Series,
    trading_days_per_year: int,
) -> dict[str, float]:
    """相对基准：超额收益、信息比率、胜出月份比例。"""
    equity_dates = (
        equity_df["trade_date"]
        if "trade_date" in equity_df.columns
        else equity_df.index
    )
    aligned_equity = pd.Series(
        equity_df["equity"].astype(float).to_numpy(),
        index=pd.DatetimeIndex(pd.to_datetime(equity_dates)),
    )
    benchmark = benchmark.astype(float).copy()
    benchmark.index = pd.DatetimeIndex(pd.to_datetime(benchmark.index))
    aligned_equity = aligned_equity.loc[~aligned_equity.index.duplicated(keep="last")]
    benchmark = benchmark.loc[~benchmark.index.duplicated(keep="last")]
    benchmark = benchmark.reindex(aligned_equity.index).dropna()
    equity_aligned = aligned_equity.reindex(benchmark.index)

    eq_ret = equity_aligned.pct_change().dropna()
    bm_ret = benchmark.pct_change().dropna()
    common = eq_ret.index.intersection(bm_ret.index)
    eq_ret = eq_ret.reindex(common)
    bm_ret = bm_ret.reindex(common)

    if len(common) < 2:
        return {
            "excess_return": float("nan"),
            "information_ratio": float("nan"),
            "winning_month_ratio": float("nan"),
        }

    excess = eq_ret - bm_ret
    total_excess = float((1.0 + eq_ret).prod() / (1.0 + bm_ret).prod() - 1.0)
    tracking_error = float(excess.std(ddof=1)) if len(excess) > 1 else 0.0
    info_ratio = (
        float(excess.mean()) / tracking_error * np.sqrt(trading_days_per_year)
        if tracking_error > 0
        else 0.0
    )

    monthly = pd.DataFrame(
        {"equity": eq_ret + 1.0, "benchmark": bm_ret + 1.0}
    ).resample("ME").apply(lambda g: g.prod() - 1.0)
    monthly = monthly.dropna()
    winning_ratio = (
        float((monthly["equity"] > monthly["benchmark"]).mean()) if len(monthly) else float("nan")
    )

    return {
        "excess_return": total_excess,
        "information_ratio": info_ratio,
        "winning_month_ratio": winning_ratio,
    }
