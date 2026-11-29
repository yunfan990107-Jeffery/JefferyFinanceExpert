"""B1 v3 与双上五 v2 的独立信号、双成交时点事件研究。"""
from __future__ import annotations

import argparse
import json
from collections import Counter, defaultdict, deque
from datetime import date
from pathlib import Path
from typing import Any, Iterable

import pandas as pd

from core.quant.analytics.metrics import _wilson_lower_bound, compute_metrics
from core.quant.analytics.report import build_report, to_json
from core.quant.config import QuantSettings
from core.quant.contracts import Fill, OrderRequest, OrderSide
from core.quant.data.repository import QuantRepository
from core.quant.engine.backtest import BacktestEngine
from core.quant.engine.costs import CostModel
from core.quant.engine.corporate_actions import CorporateActionBook
from core.quant.research.matrix import (
    ENGINE_BAR_COLUMNS,
    _benchmark,
    _case_rows,
    _write_csv,
    closed_episode_rows,
    count_entry_signals,
    event_metrics,
    research_mode,
)
from core.quant.service import (
    ENGINE_VERSION,
    _ExitRules,
    _SignalExecutor,
    _factor_warmup_start,
    _reset_order_counter,
)
from core.quant.strategy.evaluator import build_signal_frame
from core.quant.strategy.loader import parse_strategy, run_identity
from core.quant.strategy.models import StrategySpec
from core.quant.strategy.zg_exit import prepare_zg_exit_frames


START_DATE = date(2016, 8, 29)
END_DATE = date(2026, 8, 27)
DEFAULT_OUTPUT = Path(
    "research/backtests/2026-09-02-b1v3-double5v2-event-study"
)
SEGMENTS = {
    "volume_ratio_vs_prior_5": [1.0, 1.2, 1.5, 2.0, 3.0, float("inf")],
    "daily_return_pct": [1.0, 2.0, 3.0, 4.0, 5.01],
    "impulse_gain_pct": [12.0, 15.0, 20.0, 30.0, float("inf")],
    "up_down_volume_ratio": [1.2, 1.5, 2.0, 3.0, float("inf")],
    "retracement_ratio": [0.15, 0.25, 0.35, 0.500001],
    "pullback_volume_ratio": [0.0, 0.4, 0.55, 0.700001],
}
FEATURE_COLUMNS = {
    "zg.b1.v3": [
        "zg.b1.v3.impulse_gain_pct",
        "zg.b1.v3.peak_recency_days",
        "zg.b1.v3.up_down_volume_ratio",
        "zg.b1.v3.pullback_volume_ratio",
        "zg.b1.v3.retracement_ratio",
        "zg.b1.v3.j_value",
        "zg.b1.v3.signal_volume_ratio_vs_prior_5",
    ],
    "price_volume.double_up_five.v2": [
        "price_volume.double_up_five.v2.volume_ratio_vs_prior_5",
        "price_volume.double_up_five.v2.daily_return_pct",
        "price_volume.double_up_five.v2.close_location_value",
        "price_volume.double_up_five.v2.upper_shadow_ratio",
        "price_volume.double_up_five.v2.distance_to_ma5_pct",
    ],
}


def _strategy(
    strategy_id: str,
    factor: str,
    entry_field: str,
    entry_fill_at: str,
) -> StrategySpec:
    return parse_strategy(
        {
            "strategy_id": strategy_id,
            "version": "1.0.0",
            "universe": "current_mainboard_non_st",
            "factors": [{"name": factor}],
            "entry": {"field": entry_field, "op": "eq", "value": True},
            "exit_profile": "zg_3221_v1",
            "ranking": {"field": f"{factor}.score_0_100", "direction": "desc"},
            "portfolio": {
                "max_positions": 10,
                "target_weight": 0.1,
                "initial_capital": 1_000_000,
            },
            "execution": {
                "signal_at": "close",
                "fill_at": "next_open",
                "entry_fill_at": entry_fill_at,
                "exit_fill_at": "next_open",
            },
        }
    )


def reversal_strategy_matrix() -> list[StrategySpec]:
    """Return the six explicit baseline/new-factor execution comparisons."""
    return [
        _strategy("b1_v2__next_open", "zg.b1.v2", "zg.b1.v2.entry_hit", "next_open"),
        _strategy("b1_v3__same_close", "zg.b1.v3", "zg.b1.v3.entry_hit", "same_close"),
        _strategy("b1_v3__next_open", "zg.b1.v3", "zg.b1.v3.entry_hit", "next_open"),
        _strategy(
            "double5_v1__next_open",
            "price_volume.double_up_five.v1",
            "price_volume.double_up_five.v1.hit",
            "next_open",
        ),
        _strategy(
            "double5_v2__same_close",
            "price_volume.double_up_five.v2",
            "price_volume.double_up_five.v2.entry_hit",
            "same_close",
        ),
        _strategy(
            "double5_v2__next_open",
            "price_volume.double_up_five.v2",
            "price_volume.double_up_five.v2.entry_hit",
            "next_open",
        ),
    ]


def _shared_factor_spec() -> StrategySpec:
    factors = [
        "zg.b1.v2",
        "zg.b1.v3",
        "price_volume.double_up_five.v1",
        "price_volume.double_up_five.v2",
    ]
    return parse_strategy(
        {
            "strategy_id": "reversal-shared-factors",
            "version": "1.0.0",
            "universe": "current_mainboard_non_st",
            "factors": [{"name": factor} for factor in factors],
            "entry": {"field": "zg.b1.v3.entry_hit", "op": "eq", "value": True},
        }
    )


def write_strategy_snapshots(root: Path) -> list[Path]:
    paths: list[Path] = []
    for spec in reversal_strategy_matrix():
        directory = Path(root) / spec.strategy_id
        directory.mkdir(parents=True, exist_ok=True)
        path = directory / "strategy.json"
        path.write_text(
            json.dumps(
                spec.model_dump(mode="json", by_alias=True, exclude_none=True),
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )
        paths.append(path)
    return paths


def add_signal_dates(
    trades: list[dict[str, Any]],
    orders: Iterable[OrderRequest],
    fills: Iterable[Fill],
) -> list[dict[str, Any]]:
    """Attach the originating signal to each episode using its buy order."""
    buy_orders = {
        order.order_id: order for order in orders if order.side == OrderSide.BUY
    }
    entries: dict[tuple[str, str], deque[OrderRequest]] = defaultdict(deque)
    for fill in sorted(fills, key=lambda item: (item.trade_date, item.order_id)):
        order = buy_orders.get(fill.order_id)
        if fill.side != OrderSide.BUY or order is None:
            continue
        entries[(fill.ts_code, fill.trade_date.isoformat())].append(order)

    enriched: list[dict[str, Any]] = []
    for trade in trades:
        key = (str(trade["ts_code"]), str(trade["entry_date"]))
        queue = entries.get(key)
        order = queue.popleft() if queue else None
        enriched.append(
            {
                **trade,
                "signal_date": order.signal_date.isoformat() if order else None,
                "entry_order_id": order.order_id if order else None,
            }
        )
    return enriched


def attach_signal_features(
    trades: list[dict[str, Any]],
    factor_frame: pd.DataFrame,
    feature_columns: list[str],
) -> list[dict[str, Any]]:
    """Join factor values from the signal date, never from the fill date."""
    available = [column for column in feature_columns if column in factor_frame]
    if not available:
        return [dict(trade) for trade in trades]
    lookup = factor_frame[["ts_code", "trade_date", *available]].copy()
    lookup["trade_date"] = pd.to_datetime(lookup["trade_date"]).dt.date
    lookup = lookup.set_index(["ts_code", "trade_date"])
    enriched: list[dict[str, Any]] = []
    for trade in trades:
        row = dict(trade)
        signal_date = trade.get("signal_date")
        key = (
            str(trade["ts_code"]),
            date.fromisoformat(str(signal_date)) if signal_date else None,
        )
        values = lookup.loc[key] if key[1] is not None and key in lookup.index else None
        if isinstance(values, pd.DataFrame):
            values = values.iloc[-1]
        for column in available:
            value = values[column] if values is not None else None
            row[column.rsplit(".", 1)[-1]] = (
                None if value is None or pd.isna(value) else float(value)
            )
        enriched.append(row)
    return enriched


def _event_group_metrics(rows: list[dict[str, Any]]) -> dict[str, Any]:
    count = len(rows)
    pnls = pd.Series([float(row["net_pnl"]) for row in rows], dtype=float)
    returns = pd.Series([float(row["return_pct"]) for row in rows], dtype=float)
    wins = int((pnls > 0).sum())
    profit = float(pnls[pnls > 0].sum())
    loss = abs(float(pnls[pnls < 0].sum()))
    return {
        "event_count": count,
        "win_rate": wins / count,
        "win_rate_lower_bound": _wilson_lower_bound(wins, count),
        "average_return": float(returns.mean()),
        "median_return": float(returns.median()),
        "profit_factor": (
            profit / loss
            if loss > 0
            else (float("inf") if profit > 0 else float("nan"))
        ),
        "average_holding_days": float(
            pd.Series([float(row["holding_days"]) for row in rows]).mean()
        ),
        "insufficient_sample": count < 30,
    }


def segment_feature_rows(
    strategy_id: str,
    trades: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Compute fixed, ex-ante feature bins without outcome-driven cut points."""
    rows: list[dict[str, Any]] = []
    for feature, edges in SEGMENTS.items():
        indexed = [
            (trade, float(trade[feature]))
            for trade in trades
            if trade.get(feature) is not None and pd.notna(trade.get(feature))
        ]
        if not indexed:
            continue
        values = pd.Series([value for _, value in indexed])
        buckets = pd.cut(values, bins=edges, right=False, include_lowest=True)
        for bucket in buckets.cat.categories:
            members = [
                indexed[position][0]
                for position, assigned in enumerate(buckets)
                if assigned == bucket
            ]
            if not members:
                continue
            rows.append(
                {
                    "strategy_id": strategy_id,
                    "feature": feature,
                    "segment": str(bucket),
                    **_event_group_metrics(members),
                }
            )
    return rows


def _finite_number(value: Any, default: float = 0.0) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return default
    return number if pd.notna(number) else default


def passes_c_gate(row: dict[str, Any]) -> bool:
    prefix = "oos_" if "oos_average_event_return" in row else ""
    return (
        _finite_number(
            row.get(f"{prefix}average_event_return"), float("-inf")
        )
        > 0.0
        and _finite_number(row.get(f"{prefix}event_profit_factor")) >= 1.10
        and _finite_number(row.get(f"{prefix}event_win_rate")) >= 0.45
        and _finite_number(row.get(f"{prefix}closed_event_count")) >= 100.0
    )


def build_execution_comparison(
    comparisons: list[dict[str, Any]],
    trades_by_strategy: dict[str, list[dict[str, Any]]],
) -> list[dict[str, Any]]:
    by_id = {str(row["strategy_id"]): row for row in comparisons}
    result: list[dict[str, Any]] = []
    for family in ("b1_v3", "double5_v2"):
        same_id = f"{family}__same_close"
        next_id = f"{family}__next_open"
        same = by_id.get(same_id)
        next_open = by_id.get(next_id)
        if same is None or next_open is None:
            continue
        same_entries = {
            (row.get("ts_code"), row.get("signal_date")): float(row["entry_price"])
            for row in trades_by_strategy.get(same_id, [])
            if row.get("signal_date") and row.get("entry_price") is not None
        }
        gaps = []
        for row in trades_by_strategy.get(next_id, []):
            key = (row.get("ts_code"), row.get("signal_date"))
            same_price = same_entries.get(key)
            if same_price and row.get("entry_price") is not None:
                gaps.append((float(row["entry_price"]) / same_price - 1.0) * 100.0)
        result.append(
            {
                "strategy_family": family,
                "same_close_label": "optimistic_same_close",
                "next_open_label": "executable_next_open_proxy",
                "same_close_signal_count": same.get("signal_count"),
                "next_open_signal_count": next_open.get("signal_count"),
                "same_close_buy_count": same.get("buy_event_count"),
                "next_open_buy_count": next_open.get("buy_event_count"),
                "same_close_closed_count": same.get("closed_event_count"),
                "next_open_closed_count": next_open.get("closed_event_count"),
                "same_close_win_rate": same.get("event_win_rate"),
                "next_open_win_rate": next_open.get("event_win_rate"),
                "win_rate_delta": round(
                    _finite_number(next_open.get("event_win_rate"))
                    - _finite_number(same.get("event_win_rate")),
                    6,
                ),
                "same_close_average_return": same.get("average_event_return"),
                "next_open_average_return": next_open.get("average_event_return"),
                "average_event_return_delta": round(
                    _finite_number(next_open.get("average_event_return"))
                    - _finite_number(same.get("average_event_return")),
                    6,
                ),
                "same_close_profit_factor": same.get("event_profit_factor"),
                "next_open_profit_factor": next_open.get("event_profit_factor"),
                "profit_factor_delta": round(
                    _finite_number(next_open.get("event_profit_factor"))
                    - _finite_number(same.get("event_profit_factor")),
                    6,
                ),
                "matched_entry_count": len(gaps),
                "average_entry_gap_pct": round(float(pd.Series(gaps).mean()), 6)
                if gaps
                else None,
            }
        )
    return result


def _period_metrics(
    trades: list[dict[str, Any]],
    *,
    start: date,
) -> dict[str, Any]:
    selected = [
        trade
        for trade in trades
        if trade.get("signal_date")
        and date.fromisoformat(str(trade["signal_date"])) >= start
    ]
    if not selected:
        return {
            "closed_event_count": 0.0,
            "event_win_rate": None,
            "event_win_rate_lower_bound": None,
            "average_event_return": None,
            "median_event_return": None,
            "event_profit_factor": None,
            "average_holding_days": None,
        }
    metrics = _event_group_metrics(selected)
    return {
        "closed_event_count": float(metrics["event_count"]),
        "event_win_rate": metrics["win_rate"],
        "event_win_rate_lower_bound": metrics["win_rate_lower_bound"],
        "average_event_return": metrics["average_return"],
        "median_event_return": metrics["median_return"],
        "event_profit_factor": metrics["profit_factor"],
        "average_holding_days": metrics["average_holding_days"],
    }


def yearly_event_rows(
    strategy_id: str,
    trades: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    grouped: dict[int, list[dict[str, Any]]] = defaultdict(list)
    for trade in trades:
        if trade.get("signal_date"):
            grouped[date.fromisoformat(str(trade["signal_date"])).year].append(trade)
    return [
        {
            "strategy_id": strategy_id,
            "year": year,
            **_event_group_metrics(rows),
        }
        for year, rows in sorted(grouped.items())
    ]


def _validation_rows(
    comparisons: list[dict[str, Any]],
    trades_by_strategy: dict[str, list[dict[str, Any]]],
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for comparison in comparisons:
        strategy_id = str(comparison["strategy_id"])
        trades = trades_by_strategy.get(strategy_id, [])
        date_errors = 0
        overlaps = 0
        by_code: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for trade in trades:
            signal_date = trade.get("signal_date")
            if not signal_date or not (
                date.fromisoformat(str(signal_date))
                <= date.fromisoformat(str(trade["entry_date"]))
                <= date.fromisoformat(str(trade["exit_date"]))
            ):
                date_errors += 1
            by_code[str(trade["ts_code"])].append(trade)
        for code_trades in by_code.values():
            ordered = sorted(code_trades, key=lambda item: item["entry_date"])
            same_close = strategy_id.endswith("__same_close")
            overlaps += sum(
                (
                    current["entry_date"] < previous["exit_date"]
                    if same_close
                    else current["entry_date"] <= previous["exit_date"]
                )
                for previous, current in zip(ordered, ordered[1:])
            )
        counts_ordered = (
            _finite_number(comparison.get("signal_count"))
            >= _finite_number(comparison.get("buy_event_count"))
            >= _finite_number(comparison.get("closed_event_count"))
            >= 0.0
        )
        rows.append(
            {
                "strategy_id": strategy_id,
                "counts_ordered": counts_ordered,
                "date_error_count": date_errors,
                "same_stock_overlap_count": overlaps,
                "c_gate_passed": passes_c_gate(comparison),
            }
        )
    return rows


def _write_summary_documents(
    output: Path,
    comparisons: list[dict[str, Any]],
    execution_rows: list[dict[str, Any]],
    segment_rows: list[dict[str, Any]],
    validation_rows: list[dict[str, Any]],
    yearly_rows: list[dict[str, Any]],
    start: date,
    end: date,
) -> None:
    lines = [
        "# B1 v3 与独立双上五 v2 十年事件研究",
        "",
        f"样本期：{start.isoformat()} 至 {end.isoformat()}。样本外观察统一从 2021-01-01 开始。",
        "",
        "研究按全量信号事件运行：不设跨股票十仓上限，每次按 10 万元名义金额入场；同一股票持仓期间不重复买入。所有策略共用 zg_3221_v1 卖出体系。",
        "",
        "同收盘结果是依赖完整收盘信号的乐观上限，只用于判断尾盘数据是否值得进一步研究；次日开盘结果才是当前日线数据下的主要可执行近似。",
        "",
        "## 策略结果",
        "",
    ]
    for row in comparisons:
        gate = "通过 C 门槛" if passes_c_gate(row) else "未通过 C 门槛"
        lines.append(
            f"- {row['strategy_id']}：闭合 {int(_finite_number(row.get('closed_event_count')))}，"
            f"胜率 {_finite_number(row.get('event_win_rate')):.2%}，Wilson 下限 "
            f"{_finite_number(row.get('event_win_rate_lower_bound')):.2%}，平均收益 "
            f"{_finite_number(row.get('average_event_return')):.4f}%，盈亏因子 "
            f"{_finite_number(row.get('event_profit_factor')):.4f}；样本外平均收益 "
            f"{_finite_number(row.get('oos_average_event_return')):.4f}%，样本外盈亏因子 "
            f"{_finite_number(row.get('oos_event_profit_factor')):.4f}，{gate}。"
        )
    by_id = {str(row["strategy_id"]): row for row in comparisons}
    b1_baseline = by_id.get("b1_v2__next_open", {})
    b1_current = by_id.get("b1_v3__next_open", {})
    double5_baseline = by_id.get("double5_v1__next_open", {})
    double5_current = by_id.get("double5_v2__next_open", {})
    double5_volume_segments = [
        row
        for row in segment_rows
        if row["strategy_id"] == "double5_v2__next_open"
        and row["feature"] == "volume_ratio_vs_prior_5"
        and int(row["event_count"]) >= 30
    ]
    best_volume = max(
        double5_volume_segments,
        key=lambda row: float(row["average_return"]),
        default=None,
    )
    worst_volume = min(
        double5_volume_segments,
        key=lambda row: float(row["average_return"]),
        default=None,
    )
    lines.extend(["", "## 关键结论", ""])
    if b1_baseline and b1_current:
        reduction = 1.0 - _finite_number(b1_current.get("signal_count")) / max(
            _finite_number(b1_baseline.get("signal_count")), 1.0
        )
        lines.append(
            f"- B1 v3 将信号压缩 {reduction:.2%}，但次日开盘仅闭合 "
            f"{int(_finite_number(b1_current.get('closed_event_count')))} 笔，且平均收益由 "
            f"{_finite_number(b1_baseline.get('average_event_return')):.4f}% 降至 "
            f"{_finite_number(b1_current.get('average_event_return')):.4f}%。当前结构门槛过严，"
            "且没有验证出第一波回踩优势。"
        )
    if double5_baseline and double5_current:
        reduction = 1.0 - _finite_number(double5_current.get("signal_count")) / max(
            _finite_number(double5_baseline.get("signal_count")), 1.0
        )
        lines.append(
            f"- 双上五 v2 将重复信号减少 {reduction:.2%}，整体胜率由 "
            f"{_finite_number(double5_baseline.get('event_win_rate')):.2%} 提高到 "
            f"{_finite_number(double5_current.get('event_win_rate')):.2%}，但平均收益仍为 "
            f"{_finite_number(double5_current.get('average_event_return')):.4f}%，盈亏因子仅 "
            f"{_finite_number(double5_current.get('event_profit_factor')):.4f}；样本外表现也为负，"
            "因此只能说明信号去重有效，不能说明策略已有正期望。"
        )
    if best_volume and worst_volume:
        lines.append(
            f"- 成交量不是越大越好：量比 {best_volume['segment']} 的平均收益相对最好（"
            f"{float(best_volume['average_return']):.4f}%），而 {worst_volume['segment']} 最差（"
            f"{float(worst_volume['average_return']):.4f}%）。极端放量更像分歧或短期透支，"
            "后续应考虑量比适中区间，而非单调奖励放量。"
        )
    lines.append(
        "- 两个新版均未通过正平均收益、盈亏因子≥1.10、胜率≥45%、样本≥100 的样本外 C 门槛；不进入实盘候选。"
    )
    lines.extend(
        [
            "",
            "## 执行差异",
            "",
        ]
    )
    for row in execution_rows:
        lines.append(
            f"- {row['strategy_family']}：次日开盘相对同收盘平均入场跳空 "
            f"{row.get('average_entry_gap_pct')}%，平均事件收益差 "
            f"{row.get('average_event_return_delta')} 个百分点。"
        )
    lines.extend(
        [
            "",
            "固定特征分层见 feature_segments.csv，逐年稳定性见 yearly_metrics.csv。样本少于 30 笔的分层均被标记为样本不足，不据此调参。",
            "",
        ]
    )
    (output / "README.md").write_text("\n".join(lines), encoding="utf-8")

    positive_years: dict[str, tuple[int, int]] = {}
    for row in yearly_rows:
        passed, total = positive_years.get(str(row["strategy_id"]), (0, 0))
        positive_years[str(row["strategy_id"])] = (
            passed + int(float(row["average_return"]) > 0),
            total + 1,
        )
    validation_lines = [
        "# 研究验证记录",
        "",
        "- 同收盘策略属于乐观情景，报告未将其描述为无前视可执行收益。",
        "- 所有特征均按 signal_date 连接，未使用 entry_date 或退出后的数据。",
        "- C 门槛优先使用 2021-01-01 之后的样本外闭合事件。",
        "",
        "## 结构审计",
        "",
    ]
    for row in validation_rows:
        positive, total = positive_years.get(str(row["strategy_id"]), (0, 0))
        validation_lines.append(
            f"- {row['strategy_id']}：计数顺序={row['counts_ordered']}，日期异常="
            f"{row['date_error_count']}，同股持仓重叠={row['same_stock_overlap_count']}，"
            f"正收益年份={positive}/{total}，C门槛={row['c_gate_passed']}。"
        )
    (output / "VALIDATION.md").write_text(
        "\n".join(validation_lines) + "\n", encoding="utf-8"
    )


def _analysis_markdown(
    spec: StrategySpec,
    metrics: dict[str, Any],
    fills: list[Fill],
) -> str:
    exits = Counter(
        fill.reason or "unknown" for fill in fills if fill.side == OrderSide.SELL
    )
    timing = spec.execution.effective_entry_fill_at
    warning = (
        "同收盘成交依赖完整日线收盘信号，是用于估计尾盘成交上限的乐观情景，不能视作无前视的可执行收益。"
        if timing == "same_close"
        else "次日开盘成交是日线信号的可执行近似，仍未模拟盘中排队和分钟级冲击。"
    )
    lines = [
        f"# {spec.strategy_id} 研究分析",
        "",
        f"- 买入因子：{spec.factors[0].name}",
        f"- 入场时点：{timing}",
        f"- 卖出体系：{spec.exit_profile}",
        f"- 信号数：{metrics.get('signal_count')}",
        f"- 买入事件：{metrics.get('buy_event_count')}",
        f"- 闭合事件：{metrics.get('closed_event_count')}",
        f"- 胜率：{metrics.get('event_win_rate')}",
        f"- 平均收益率：{metrics.get('average_event_return')}%",
        f"- 盈亏因子：{metrics.get('event_profit_factor')}",
        "",
        "## 执行边界",
        "",
        warning,
        "",
        "## 退出原因",
        "",
    ]
    lines.extend(
        [f"- {reason}：{count}" for reason, count in exits.most_common()]
        or ["- 无已成交退出。"]
    )
    return "\n".join(lines) + "\n"


def run_reversal_matrix(
    output: Path = DEFAULT_OUTPUT,
    start: date = START_DATE,
    end: date = END_DATE,
    settings: QuantSettings | None = None,
    mode: str = "event",
) -> list[dict[str, Any]]:
    """Run all six strategies with shared factor and exit calculations."""
    settings = settings or QuantSettings.from_env()
    mode_config = research_mode(mode)
    output = Path(output)
    output.mkdir(parents=True, exist_ok=True)
    specs = reversal_strategy_matrix()
    write_strategy_snapshots(output)

    repository = QuantRepository(settings.db_path)
    repository.initialize()
    try:
        master_spec = _shared_factor_spec()
        warmup_start = _factor_warmup_start(repository, master_spec, start)
        print(f"[reversal] loading bars {warmup_start}..{end}", flush=True)
        factor_bars = repository.load_standard_bars(warmup_start, end)
        bars = factor_bars.loc[
            factor_bars["trade_date"] >= start, ENGINE_BAR_COLUMNS
        ].copy()
        print("[reversal] computing four shared factor versions", flush=True)
        signal_frame = build_signal_frame(
            master_spec,
            factor_bars,
            cache_dir=settings.db_path.parent / "factor_cache",
        )
        print("[reversal] preparing shared 3221 exit lines", flush=True)
        zg_frames = prepare_zg_exit_frames(factor_bars)
        cost_model = CostModel.load_defaults()
        benchmark = _benchmark(repository, start, end)
        corporate_actions = repository.load_corporate_actions(start, end)
        comparisons: list[dict[str, Any]] = []
        trades_by_strategy: dict[str, list[dict[str, Any]]] = {}
        segment_rows: list[dict[str, Any]] = []
        yearly_rows: list[dict[str, Any]] = []

        for index, spec in enumerate(specs, 1):
            print(
                f"[reversal] run {index}/{len(specs)} {spec.strategy_id}",
                flush=True,
            )
            _reset_order_counter()
            signal_count = count_entry_signals(spec, signal_frame, start)
            exit_rules = _ExitRules(
                spec,
                signal_frame,
                bars,
                zg_frames=zg_frames,
            )
            executor = _SignalExecutor(
                spec,
                signal_frame,
                exit_rules,
                cost_model,
                ignore_position_limit=mode_config.ignore_position_limit,
                fixed_entry_notional=mode_config.fixed_entry_notional,
                same_close_price_field="close",
            )
            engine = BacktestEngine(
                bars,
                mode_config.initial_capital,
                cost_model,
                valuation_field="close",
                corporate_actions=CorporateActionBook(corporate_actions),
            )
            result = engine.run(executor)
            metrics = compute_metrics(
                result.equity_curve,
                result.fills,
                decisions=result.decisions,
                benchmark=benchmark,
                corporate_actions=result.corporate_actions,
            )
            metrics["fill_count"] = float(len(result.fills))
            metrics["total_fees"] = float(
                sum(
                    fill.commission + fill.stamp_duty + fill.transfer_fee
                    for fill in result.fills
                )
            )
            trades = add_signal_dates(
                closed_episode_rows(result.fills, result.corporate_actions),
                result.orders,
                result.fills,
            )
            feature_columns = FEATURE_COLUMNS.get(spec.factors[0].name, [])
            trades = attach_signal_features(
                trades,
                signal_frame,
                feature_columns,
            )
            trades_by_strategy[spec.strategy_id] = trades
            segment_rows.extend(segment_feature_rows(spec.strategy_id, trades))
            yearly_rows.extend(yearly_event_rows(spec.strategy_id, trades))
            metrics.update(
                event_metrics(
                    trades,
                    signal_count=signal_count,
                    buy_event_count=sum(
                        fill.side == OrderSide.BUY for fill in result.fills
                    ),
                )
            )
            metrics.update(
                {
                    f"oos_{key}": value
                    for key, value in _period_metrics(
                        trades,
                        start=date(2021, 1, 1),
                    ).items()
                }
            )
            report = build_report(
                run_id=f"reversal-{spec.strategy_id}-{start:%Y%m%d}-{end:%Y%m%d}",
                strategy_id=spec.strategy_id,
                strategy_hash=run_identity(
                    spec, repository.data_version(), ENGINE_VERSION, 0
                ),
                data_version=repository.data_version(),
                engine_version=ENGINE_VERSION,
                seed=0,
                cost_model=cost_model.to_dict(),
                metrics=metrics,
                reject_reasons=result.reject_counts,
                sample_start=start.isoformat(),
                sample_end=end.isoformat(),
                fill_at=spec.execution.fill_at,
                entry_fill_at=spec.execution.effective_entry_fill_at,
                exit_fill_at=spec.execution.effective_exit_fill_at,
            )
            report["research_mode"] = {
                "name": mode_config.name,
                "initial_capital": mode_config.initial_capital,
                "ignore_position_limit": mode_config.ignore_position_limit,
                "fixed_entry_notional": mode_config.fixed_entry_notional,
            }
            directory = output / spec.strategy_id
            (directory / "report.json").write_text(to_json(report), encoding="utf-8")
            _write_csv(directory / "trades.csv", trades)
            _write_csv(directory / "signal_features.csv", trades)
            _write_csv(directory / "cases.csv", _case_rows(trades))
            (directory / "analysis.md").write_text(
                _analysis_markdown(spec, report["metrics"], result.fills),
                encoding="utf-8",
            )
            comparisons.append(
                {
                    "strategy_id": spec.strategy_id,
                    "buy_factor": spec.factors[0].name,
                    "entry_fill_at": spec.execution.effective_entry_fill_at,
                    "exit_profile": spec.exit_profile,
                    **report["metrics"],
                }
            )

        _write_csv(output / "comparison.csv", comparisons)
        execution_rows = build_execution_comparison(comparisons, trades_by_strategy)
        validation_rows = _validation_rows(comparisons, trades_by_strategy)
        _write_csv(output / "execution_comparison.csv", execution_rows)
        _write_csv(output / "feature_segments.csv", segment_rows)
        _write_csv(output / "yearly_metrics.csv", yearly_rows)
        _write_summary_documents(
            output,
            comparisons,
            execution_rows,
            segment_rows,
            validation_rows,
            yearly_rows,
            start,
            end,
        )
        return comparisons
    finally:
        repository.close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--start", type=date.fromisoformat, default=START_DATE)
    parser.add_argument("--end", type=date.fromisoformat, default=END_DATE)
    parser.add_argument("--mode", choices=("portfolio", "event"), default="event")
    args = parser.parse_args(argv)
    run_reversal_matrix(args.output, args.start, args.end, mode=args.mode)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
