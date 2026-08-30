"""B1、砖型图、双上五十年策略矩阵及研究产物生成器。"""
from __future__ import annotations

import argparse
import csv
import json
import math
from collections import Counter, defaultdict, deque
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any, Iterable

import pandas as pd

from core.quant.analytics.metrics import (
    _wilson_lower_bound,
    build_trade_episodes,
    compute_metrics,
)
from core.quant.analytics.report import build_report, to_json
from core.quant.config import QuantSettings
from core.quant.contracts import Fill, OrderSide
from core.quant.data.repository import QuantRepository
from core.quant.engine.backtest import BacktestEngine
from core.quant.engine.costs import CostModel
from core.quant.engine.corporate_actions import (
    CorporateActionBook,
    CorporateActionEvent,
)
from core.quant.service import (
    ENGINE_VERSION,
    _ExitRules,
    _SignalExecutor,
    _factor_warmup_start,
    _reset_order_counter,
)
from core.quant.strategy.evaluator import build_signal_frame, evaluate_entry
from core.quant.strategy.loader import parse_strategy, run_identity
from core.quant.strategy.models import StrategySpec
from core.quant.strategy.zg_exit import (
    prepare_brick_signals,
    prepare_zg_exit_frames,
)


START_DATE = date(2016, 8, 29)
END_DATE = date(2026, 8, 27)
EVENT_INITIAL_CAPITAL = 1_000_000_000_000.0
EVENT_ENTRY_NOTIONAL = 100_000.0
DEFAULT_OUTPUT = Path(
    "research/backtests/2026-08-29-ten-year-strategy-matrix"
)

_FACTORS = {
    "b1": "zg.b1.v2",
    "brick": "zg.brick.v1",
    "double5": "price_volume.double_up_five.v1",
}
_ENTRY_FIELDS = {
    "b1": "zg.b1.v2.entry_hit",
    "brick": "zg.brick.v1.strong_entry_signal",
    "double5": "price_volume.double_up_five.v1.hit",
}
_LABELS = {"b1": "B1", "brick": "砖型图", "double5": "双上五"}
ENGINE_BAR_COLUMNS = [
    "ts_code",
    "trade_date",
    "open",
    "high",
    "low",
    "close",
    "volume_shares",
    "continuous_close",
    "up_limit",
    "down_limit",
    "is_suspended",
    "is_st_approx",
    "is_tradable",
    "is_entry_eligible",
]


@dataclass(frozen=True)
class ResearchMode:
    name: str
    initial_capital: float
    ignore_position_limit: bool
    fixed_entry_notional: float | None


def research_mode(name: str) -> ResearchMode:
    if name == "portfolio":
        return ResearchMode("portfolio", 1_000_000.0, False, None)
    if name == "event":
        return ResearchMode(
            "event",
            EVENT_INITIAL_CAPITAL,
            True,
            EVENT_ENTRY_NOTIONAL,
        )
    raise ValueError(f"unknown research mode: {name}")


def _strategy(keys: tuple[str, ...], exit_profile: str) -> StrategySpec:
    suffix = "ultrashort" if exit_profile == "zg_brick_ultrashort_v2" else "standard"
    strategy_id = f"{'_'.join(keys)}__{suffix}"
    leaves = [
        {"field": _ENTRY_FIELDS[key], "op": "eq", "value": True}
        for key in keys
    ]
    entry: dict[str, Any] = leaves[0] if len(leaves) == 1 else {"all": leaves}
    return parse_strategy(
        {
            "strategy_id": strategy_id,
            "version": "2.0.0",
            "universe": "current_mainboard_non_st",
            "factors": [{"name": _FACTORS[key]} for key in keys],
            "entry": entry,
            "exit_profile": exit_profile,
            "ranking": {"field": "entry_score", "direction": "desc"},
            "portfolio": {
                "max_positions": 10,
                "target_weight": 0.1,
                "initial_capital": 1_000_000,
            },
            "execution": {"signal_at": "close", "fill_at": "next_open"},
        }
    )


def strategy_matrix() -> list[StrategySpec]:
    combinations = [
        ("b1",),
        ("brick",),
        ("double5",),
        ("b1", "brick"),
        ("b1", "double5"),
        ("brick", "double5"),
        ("b1", "brick", "double5"),
    ]
    result: list[StrategySpec] = []
    for keys in combinations:
        result.append(_strategy(keys, "zg_standard_v2"))
        if "brick" in keys:
            result.append(_strategy(keys, "zg_brick_ultrashort_v2"))
    return result


def write_strategy_snapshots(root: Path) -> list[Path]:
    root = Path(root)
    paths: list[Path] = []
    for spec in strategy_matrix():
        directory = root / spec.strategy_id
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


def closed_trade_rows(fills: Iterable[Fill]) -> list[dict[str, Any]]:
    lots: dict[str, deque[dict[str, Any]]] = defaultdict(deque)
    rows: list[dict[str, Any]] = []
    ordered = sorted(fills, key=lambda item: (item.trade_date, item.order_id))
    for fill in ordered:
        fees = fill.commission + fill.stamp_duty + fill.transfer_fee
        if fill.side == OrderSide.BUY:
            lots[fill.ts_code].append(
                {
                    "date": fill.trade_date,
                    "price": fill.price,
                    "unit_cost": fill.price + fees / fill.quantity,
                    "quantity": fill.quantity,
                }
            )
            continue
        unit_proceeds = fill.price - fees / fill.quantity
        remaining = fill.quantity
        while remaining > 0 and lots[fill.ts_code]:
            lot = lots[fill.ts_code][0]
            matched = min(remaining, int(lot["quantity"]))
            gross = (fill.price - float(lot["price"])) * matched
            net = (unit_proceeds - float(lot["unit_cost"])) * matched
            rows.append(
                {
                    "ts_code": fill.ts_code,
                    "entry_date": lot["date"].isoformat(),
                    "exit_date": fill.trade_date.isoformat(),
                    "quantity": matched,
                    "entry_price": round(float(lot["price"]), 4),
                    "exit_price": round(fill.price, 4),
                    "gross_pnl": round(gross, 2),
                    "net_pnl": round(net, 2),
                    "return_pct": round(
                        net / (float(lot["unit_cost"]) * matched) * 100.0, 4
                    ),
                    "holding_days": (fill.trade_date - lot["date"]).days,
                    "exit_reason": fill.reason or "unknown",
                }
            )
            remaining -= matched
            lot["quantity"] -= matched
            if lot["quantity"] == 0:
                lots[fill.ts_code].popleft()
    return rows


def closed_episode_rows(
    fills: Iterable[Fill],
    corporate_actions: list[CorporateActionEvent] | None = None,
) -> list[dict[str, Any]]:
    """生成与胜率指标一致的完整持仓周期明细。"""
    ordered_fills = sorted(fills, key=lambda item: (item.trade_date, item.order_id))
    exit_reasons = {
        (fill.ts_code, fill.trade_date): fill.reason or "unknown"
        for fill in ordered_fills
        if fill.side == OrderSide.SELL
    }
    rows: list[dict[str, Any]] = []
    for episode in build_trade_episodes(ordered_fills, corporate_actions):
        invested = episode.average_entry_price * episode.quantity_bought
        rows.append(
            {
                "ts_code": episode.ts_code,
                "entry_date": episode.entry_date.isoformat(),
                "exit_date": episode.exit_date.isoformat(),
                "quantity_bought": episode.quantity_bought,
                "quantity_sold": episode.quantity_sold,
                "entry_price": round(episode.average_entry_price, 4),
                "exit_price": round(episode.average_exit_price, 4),
                "gross_pnl": round(episode.gross_pnl, 2),
                "net_pnl": round(episode.net_pnl, 2),
                "return_pct": round(
                    episode.net_pnl / invested * 100.0 if invested > 0 else 0.0,
                    4,
                ),
                "holding_days": episode.holding_days,
                "exit_reason": exit_reasons.get(
                    (episode.ts_code, episode.exit_date), "unknown"
                ),
            }
        )
    return rows


def event_metrics(
    trades: list[dict[str, Any]],
    *,
    signal_count: int,
    buy_event_count: int,
) -> dict[str, float]:
    """汇总完整闭合事件；持平事件计入样本但不计为胜利。"""
    count = len(trades)
    if count == 0:
        return {
            "signal_count": float(signal_count),
            "buy_event_count": float(buy_event_count),
            "closed_event_count": 0.0,
            "event_win_rate": float("nan"),
            "event_win_rate_lower_bound": float("nan"),
            "average_event_return": float("nan"),
            "median_event_return": float("nan"),
            "event_profit_factor": float("nan"),
            "average_holding_days": float("nan"),
        }

    net_pnls = pd.Series([float(row["net_pnl"]) for row in trades])
    returns = pd.Series([float(row["return_pct"]) for row in trades])
    holding_days = pd.Series([float(row["holding_days"]) for row in trades])
    wins = int((net_pnls > 0).sum())
    gross_profit = float(net_pnls[net_pnls > 0].sum())
    gross_loss = abs(float(net_pnls[net_pnls < 0].sum()))
    profit_factor = (
        gross_profit / gross_loss
        if gross_loss > 0
        else (float("inf") if gross_profit > 0 else float("nan"))
    )
    return {
        "signal_count": float(signal_count),
        "buy_event_count": float(buy_event_count),
        "closed_event_count": float(count),
        "event_win_rate": wins / count,
        "event_win_rate_lower_bound": _wilson_lower_bound(wins, count),
        "average_event_return": float(returns.mean()),
        "median_event_return": float(returns.median()),
        "event_profit_factor": profit_factor,
        "average_holding_days": float(holding_days.mean()),
    }


def count_entry_signals(
    spec: StrategySpec,
    signal_frame: pd.DataFrame,
    sample_start: date,
) -> int:
    entries = evaluate_entry(spec, signal_frame).fillna(False).astype(bool)
    in_sample = signal_frame["trade_date"] >= sample_start
    return int((entries & in_sample).sum())


def _write_csv(path: Path, rows: list[dict[str, Any]]) -> None:
    if not rows:
        path.write_text("", encoding="utf-8-sig")
        return
    with path.open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


def _case_rows(trades: list[dict[str, Any]]) -> list[dict[str, Any]]:
    if not trades:
        return []
    best = max(trades, key=lambda row: float(row["net_pnl"]))
    worst = min(trades, key=lambda row: float(row["net_pnl"]))
    common_reason = Counter(row["exit_reason"] for row in trades).most_common(1)[0][0]
    typical = next(row for row in trades if row["exit_reason"] == common_reason)
    return [
        {"case_type": label, **row}
        for label, row in (("最佳", best), ("最差", worst), ("典型", typical))
    ]


def _percent(value: Any) -> str:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return "无"
    return f"{number * 100:.2f}%" if math.isfinite(number) else "无"


def _percentage_points(value: Any) -> str:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return "无"
    return f"{number:.4f}%" if math.isfinite(number) else "无"


def _rank_number(value: Any) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return float("-inf")
    return number if math.isfinite(number) else float("-inf")


def _analysis_markdown(
    spec: StrategySpec,
    metrics: dict[str, Any],
    fills: list[Fill],
    trades: list[dict[str, Any]],
    cases: list[dict[str, Any]],
    mode: str,
) -> str:
    buy_fills = [fill for fill in fills if fill.side == OrderSide.BUY]
    exits = Counter(
        fill.reason or "unknown" for fill in fills if fill.side == OrderSide.SELL
    )
    factor_names = " + ".join(
        _LABELS[key]
        for key, ref in _FACTORS.items()
        if any(factor.name == ref for factor in spec.factors)
    )
    lines = [
        f"# {spec.strategy_id} 回测分析",
        "",
        f"- 买入组合：{factor_names}（同日 AND）",
        f"- 卖出体系：{spec.exit_profile}",
        f"- 研究模式：{mode}",
        f"- 原始信号数：{metrics.get('signal_count')}",
        f"- 买入成交次数：{len(buy_fills)}",
        f"- 完整持仓周期明细：{len(trades)}",
        f"- 事件胜率：{_percent(metrics.get('event_win_rate'))}",
        f"- 事件胜率 95% Wilson 下限：{_percent(metrics.get('event_win_rate_lower_bound'))}",
        f"- 事件平均收益率：{metrics.get('average_event_return')}%",
        f"- 事件中位收益率：{metrics.get('median_event_return')}%",
        f"- 事件盈亏因子：{metrics.get('event_profit_factor')}",
        f"- 总收益：{_percent(metrics.get('total_return'))}",
        f"- 年化收益：{_percent(metrics.get('annualized_return'))}",
        f"- 最大回撤：{_percent(metrics.get('max_drawdown'))}",
        f"- 完整持仓周期胜率：{_percent(metrics.get('episode_win_rate'))}",
        f"- 夏普：{metrics.get('sharpe')}",
        f"- 资金利用率：{_percent(metrics.get('capital_utilization'))}",
        f"- 总交易费用：{metrics.get('total_fees')} 元",
        "",
        "## 结果解释",
        "",
    ]
    if len(spec.factors) > 1:
        lines.append(
            "该策略要求多个信号同日重合，理论上提高确认强度，但也会显著减少机会并降低资金利用率；应同时观察交易数，不能只看收益率。"
        )
    if any(factor.name == _FACTORS["b1"] for factor in spec.factors):
        lines.append("B1 偏向超卖后转强且伴随近期倍量，收益对反转延续和倍量阈值较敏感。")
    if any(factor.name == _FACTORS["brick"] for factor in spec.factors):
        lines.append("砖型图捕捉绿转红的短周期动量，容易受横盘反复变色与交易成本影响。")
    if any(factor.name == _FACTORS["double5"] for factor in spec.factors):
        lines.append("双上五强调价格与量能同步转强，可能在趋势段有效，也可能在单日放量后遭遇回落。")
    if spec.exit_profile == "zg_brick_ultrashort_v2":
        lines.append("超短卖出将绿砖视为无条件退出，缩短风险暴露，但会更频繁地实现小盈亏并提高成本敏感度。")
    else:
        lines.append("标准卖出同时包含硬止损、S1/S2 与放飞后的 BBI 管理，部分卖出会把一笔持仓拆成多个闭合交易片段。")
    if float(metrics.get("profit_factor") or 0.0) < 1.0:
        lines.append("盈亏因子低于 1，说明历史盈利总额不足以覆盖历史亏损总额，该版本未通过实盘候选质量门槛。")
    lines.extend(["", "## 退出原因", ""])
    if exits:
        lines.extend(f"- {reason}：{count} 次" for reason, count in exits.most_common())
    else:
        lines.append("- 无卖出成交。")
    lines.extend(["", "## 具体案例", ""])
    for case in cases:
        lines.append(
            f"- {case['case_type']}：{case['ts_code']}，{case['entry_date']} 至 {case['exit_date']}，"
            f"净收益 {case['net_pnl']} 元（{case['return_pct']}%），退出原因 {case['exit_reason']}。"
        )
    if not cases:
        lines.append("- 没有已闭合交易，无法提取案例。")
    lines.extend(
        [
            "",
            "## 解释边界",
            "",
            "本结果按上市日、退市日动态还原沪深主板股票池；历史 ST 仍为名称区间近似。信号在收盘后确认，并在下一交易日以真实开盘价尝试成交，仍无法还原盘口与排队。结果用于验证和比较规则，不构成投资建议。",
            "",
        ]
    )
    return "\n".join(lines)


def _benchmark(repository: QuantRepository, start: date, end: date) -> pd.Series | None:
    frame = repository.connection.execute(
        "SELECT trade_date, close FROM raw_index_daily "
        "WHERE ts_code = '000300.SH' AND trade_date BETWEEN ? AND ? "
        "ORDER BY trade_date",
        [start, end],
    ).df()
    if frame.empty:
        return None
    return pd.Series(frame["close"].to_numpy(), index=pd.to_datetime(frame["trade_date"]))


def run_matrix(
    output: Path = DEFAULT_OUTPUT,
    start: date = START_DATE,
    end: date = END_DATE,
    settings: QuantSettings | None = None,
    mode: str = "portfolio",
) -> list[dict[str, Any]]:
    settings = settings or QuantSettings.from_env()
    mode_config = research_mode(mode)
    output = Path(output)
    output.mkdir(parents=True, exist_ok=True)
    specs = strategy_matrix()
    write_strategy_snapshots(output)

    repository = QuantRepository(settings.db_path)
    repository.initialize()
    master_spec = next(spec for spec in specs if len(spec.factors) == 3)
    warmup_start = _factor_warmup_start(repository, master_spec, start)
    print(f"[matrix] loading bars {warmup_start}..{end}", flush=True)
    factor_bars = repository.load_standard_bars(warmup_start, end)
    bars = factor_bars.loc[
        factor_bars["trade_date"] >= start, ENGINE_BAR_COLUMNS
    ].copy()
    print(f"[matrix] computing three shared factor families", flush=True)
    signal_frame = build_signal_frame(
        master_spec,
        factor_bars,
        cache_dir=settings.db_path.parent / "factor_cache",
    )
    signal_columns = [
        "ts_code",
        "trade_date",
        "zg.b1.v2.entry_hit",
        "zg.b1.v2.score_0_100",
        "zg.brick.v1.strong_entry_signal",
        "zg.brick.v1.is_red",
        "zg.brick.v1.red_to_green",
        "zg.brick.v1.score_0_100",
        "price_volume.double_up_five.v1.hit",
        "price_volume.double_up_five.v1.score_0_100",
        "entry_score",
    ]
    signal_frame = signal_frame[signal_columns].copy()
    print("[matrix] preparing shared exit lines", flush=True)
    zg_frames = prepare_zg_exit_frames(factor_bars)
    brick_signals = prepare_brick_signals(signal_frame)
    del factor_bars
    cost_model = CostModel.load_defaults()
    print("[matrix] building shared market view", flush=True)
    engine = BacktestEngine(
        bars,
        mode_config.initial_capital,
        cost_model,
        valuation_field="close",
        corporate_actions=CorporateActionBook(
            repository.load_corporate_actions(start, end)
        ),
    )
    benchmark = _benchmark(repository, start, end)
    comparisons: list[dict[str, Any]] = []

    for index, spec in enumerate(specs, 1):
        print(f"[matrix] run {index}/11 {spec.strategy_id}", flush=True)
        _reset_order_counter()
        score_columns = [
            f"{factor.name}.score_0_100" for factor in spec.factors
        ]
        signal_frame["entry_score"] = signal_frame[score_columns].mean(
            axis=1, skipna=False
        )
        signal_count = count_entry_signals(spec, signal_frame, start)
        exit_rules = _ExitRules(
            spec,
            signal_frame,
            bars,
            zg_frames=zg_frames,
            brick_signals=brick_signals,
        )
        executor = _SignalExecutor(
            spec,
            signal_frame,
            exit_rules,
            cost_model,
            ignore_position_limit=mode_config.ignore_position_limit,
            fixed_entry_notional=mode_config.fixed_entry_notional,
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
        trades = closed_episode_rows(
            result.fills,
            result.corporate_actions,
        )
        metrics.update(
            event_metrics(
                trades,
                signal_count=signal_count,
                buy_event_count=sum(
                    fill.side == OrderSide.BUY for fill in result.fills
                ),
            )
        )
        run_id = f"matrix-{mode}-{spec.strategy_id}-{start:%Y%m%d}-{end:%Y%m%d}"
        report = build_report(
            run_id=run_id,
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
        )
        report["research_mode"] = {
            "name": mode_config.name,
            "initial_capital": mode_config.initial_capital,
            "ignore_position_limit": mode_config.ignore_position_limit,
            "fixed_entry_notional": mode_config.fixed_entry_notional,
        }
        report["trades"] = [
            {
                "trade_id": fill.order_id,
                "ts_code": fill.ts_code,
                "side": fill.side.value,
                "trade_date": fill.trade_date.isoformat(),
                "quantity": fill.quantity,
                "price": fill.price,
                "commission": fill.commission,
                "stamp_duty": fill.stamp_duty,
                "transfer_fee": fill.transfer_fee,
                "slippage": fill.slippage,
                "reason": fill.reason,
            }
            for fill in result.fills
        ]
        report["equity_curve"] = [
            {
                "trade_date": row.trade_date.isoformat(),
                "cash": row.cash,
                "market_value": row.market_value,
                "nav": row.equity,
            }
            for row in result.equity_curve.itertuples(index=False)
        ]
        directory = output / spec.strategy_id
        (directory / "report.json").write_text(to_json(report), encoding="utf-8")
        cases = _case_rows(trades)
        _write_csv(directory / "trades.csv", trades)
        _write_csv(directory / "cases.csv", cases)
        (directory / "analysis.md").write_text(
            _analysis_markdown(
                spec,
                report["metrics"],
                result.fills,
                trades,
                cases,
                mode,
            ),
            encoding="utf-8",
        )
        comparisons.append(
            {
                "strategy_id": spec.strategy_id,
                "buy_factors": "+".join(factor.name for factor in spec.factors),
                "exit_profile": spec.exit_profile,
                **report["metrics"],
            }
        )

    _write_csv(output / "comparison.csv", comparisons)
    _write_catalog(output, specs)
    _write_readme(output, comparisons, start, end, mode)
    repository.close()
    return comparisons


def _write_catalog(output: Path, specs: list[StrategySpec]) -> None:
    lines = [
        "# 买入与卖出策略目录",
        "",
        "## 买入规则",
        "",
        "- B1 v2：原严格四项全部满足，且信号日为实体不超过 3% 的缩量小阳线，此前 10 个交易日没有 S1 放量大阴线。",
        "- 砖型图：绿转红、收盘在黄线上、砖型强度大于 0.67，三项全部满足。",
        "- 双上五：近 5 日发生过向上突破 MA5、当前收盘在 MA5 上、当前成交量大于 5 日均量，三项全部满足。",
        "- 组合策略：各主项必须在同一个交易日同时成立。",
        "- 成交：信号日收盘确认，下一交易日以真实开盘价尝试成交；涨停锁死不假设成交。",
        "",
        "## 标准卖出 v2",
        "",
        "- 任意条件清仓：信号 K 线止损、黄线破位、盈利回落成本线、滴滴止损、第 4 日最大涨幅仍小于 3%、S2、放飞后连续两日跌破 BBI。",
        "- S1：大阴线且成交量大于前 5 日均量 1.5 倍，强制卖出 50%。",
        "- 放飞：最大浮盈达到 5% 后，连续两根涨幅不低于 3% 的阳线触发卖出 50%，剩余仓位进入 BBI 管理。",
        "",
        "## 砖型图超短卖出 v2",
        "",
        "- 硬止损规则继续有效。信号次日收绿，或次日仍红但之后首次红转绿，全部卖出。",
        "",
        "## 11 组实验",
        "",
    ]
    for spec in specs:
        names = " + ".join(factor.name for factor in spec.factors)
        lines.append(f"- {spec.strategy_id}：{names}；{spec.exit_profile}")
    (output / "strategy_catalog.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


def _write_readme(
    output: Path,
    comparisons: list[dict[str, Any]],
    start: date,
    end: date,
    mode: str,
) -> None:
    if mode == "event":
        _write_event_readme(output, comparisons, start, end)
        return
    ranked = sorted(
        comparisons,
        key=lambda row: float(row.get("calmar") or float("-inf")),
        reverse=True,
    )
    least_loss = max(comparisons, key=lambda row: float(row["total_return"]))
    closest_breakeven = max(
        comparisons, key=lambda row: float(row.get("profit_factor") or 0.0)
    )
    all_negative = all(float(row["total_return"]) < 0 for row in comparisons)
    lines = [
        "# B1、砖型图、双上五十年策略矩阵",
        "",
        f"样本期：{start.isoformat()} 至 {end.isoformat()}。共 {len(comparisons)} 组。",
        "",
        "本目录是 P0 可信基线：按历史日期还原主板与 ST 近似状态，信号日收盘确认、下一交易日真实开盘价成交，真实收盘价估值，并纳入实施分红送转、0.1% 滑点和 10% 成交量容量约束。",
        "",
        "旧目录 `../2026-08-29-ten-year-strategy-matrix/` 仅保留为失效工程基线，不应用于策略判断。",
        "",
        "首轮排序仅用 Calmar 作为便于浏览的风险收益指标，不能替代交易数、资金利用率、稳定性和样本偏差审查。",
        "",
        "## 首轮结论",
        "",
        (
            "- 11 组全部为负收益，首轮规则整体未通过实盘候选质量门槛。"
            if all_negative
            else "- 部分组合为正收益，仍需滚动窗口与样本外验证。"
        ),
        f"- 亏损最少的是 {least_loss['strategy_id']}，总收益 {_percent(least_loss['total_return'])}，但资金利用率仅 {_percent(least_loss['capital_utilization'])}，较小亏损主要伴随极低暴露，不能视为有效优势。",
        f"- 最接近盈亏平衡的是 {closest_breakeven['strategy_id']}，盈亏因子 {closest_breakeven['profit_factor']}；仍低于 1。",
        "- 单主项策略交易密集且盈亏因子明显低于 1；组合条件减少了交易和资金暴露，但没有把期望收益扭转为正。",
        "- 砖型图超短退出提高了成交频率和费用，效果并不稳定：部分组合回撤下降，单独砖型图反而更差。",
        "- 当前最值得继续研究的方向不是直接实盘，而是按市场状态分层、控制换手，并对触发后 1 至 10 日收益分布做事件研究。",
        "",
        "## Calmar 排序",
        "",
    ]
    for index, row in enumerate(ranked, 1):
        lines.append(
            f"{index}. {row['strategy_id']}：Calmar {row.get('calmar')}，"
            f"总收益 {_percent(row.get('total_return'))}，最大回撤 {_percent(row.get('max_drawdown'))}，"
            f"完整持仓周期 {row.get('episode_count')}。"
        )
    lines.extend(
        [
            "",
            "详细数字见 comparison.csv；每个子目录包含策略快照、原始报告、交易、案例和分析。",
            "",
        ]
    )
    (output / "README.md").write_text("\n".join(lines), encoding="utf-8")


def _write_event_readme(
    output: Path,
    comparisons: list[dict[str, Any]],
    start: date,
    end: date,
) -> None:
    ranked = sorted(
        comparisons,
        key=lambda row: _rank_number(row.get("event_win_rate_lower_bound")),
        reverse=True,
    )
    lines = [
        "# B1 v2、砖型图、双上五全量信号事件研究",
        "",
        f"样本期：{start.isoformat()} 至 {end.isoformat()}。共 {len(comparisons)} 组。",
        "",
        "本研究不设跨股票持仓数量限制，每个合格信号均有资格入场；同一股票持仓期间不重复开仓。每个事件按 10 万元目标名义金额计算，并保留真实交易费用、滑点、涨跌停、停牌、容量和公司行动约束。",
        "",
        "研究账户的 1 万亿元虚拟现金仅用于消除事件间资金竞争，因此组合总收益、年化与资金利用率不用于策略排序。胜率只统计已完全退出且净收益大于 0 的完整持仓周期。",
        "",
        "## 按 95% Wilson 胜率下限排序",
        "",
    ]
    for index, row in enumerate(ranked, 1):
        lines.append(
            f"{index}. {row['strategy_id']}：信号 {int(row['signal_count'])}，"
            f"买入事件 {int(row['buy_event_count'])}，闭合事件 {int(row['closed_event_count'])}，"
            f"胜率 {_percent(row.get('event_win_rate'))}，"
            f"95% 下限 {_percent(row.get('event_win_rate_lower_bound'))}，"
            f"平均收益 {_percentage_points(row.get('average_event_return'))}，"
            f"中位收益 {_percentage_points(row.get('median_event_return'))}，"
            f"盈亏因子 {row.get('event_profit_factor') if row.get('event_profit_factor') is not None else '无'}。"
        )
    lines.extend(
        [
            "",
            "详细数字见 comparison.csv；每个子目录包含策略快照、逐事件交易、案例、原始报告与退出原因分析。",
            "",
        ]
    )
    (output / "README.md").write_text("\n".join(lines), encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--start", type=date.fromisoformat, default=START_DATE)
    parser.add_argument("--end", type=date.fromisoformat, default=END_DATE)
    parser.add_argument(
        "--mode",
        choices=("portfolio", "event"),
        default="portfolio",
    )
    args = parser.parse_args(argv)
    run_matrix(args.output, args.start, args.end, mode=args.mode)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
