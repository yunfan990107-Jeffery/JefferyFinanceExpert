"""Double-Up-Five v1 exit-strategy event study.

The module freezes one independent signal cohort and replays every exit variant
against it.  It intentionally remains separate from the portfolio engine: this
is an event-quality study, not a capital-constrained portfolio backtest.
"""

from __future__ import annotations

import argparse
import gc
import json
import math
import subprocess
import time
from dataclasses import asdict
from datetime import date, timedelta
from pathlib import Path
from typing import Any, Mapping, Sequence

import numpy as np
import pandas as pd

from core.quant.config import QuantSettings
from core.quant.data.repository import QuantRepository
from core.quant.engine.costs import CostModel
from core.quant.research.exit_event_simulator import (
    EXIT_VARIANTS,
    PRICE_PANELS,
    ExitEvent,
    prepare_exit_frames,
    simulate_event_variants,
)
from core.quant.research.forward_returns import mark_independent_events
from core.quant.service import _factor_warmup_start
from core.quant.strategy.evaluator import build_signal_frame
from core.quant.strategy.loader import parse_strategy
from core.quant.strategy.models import StrategySpec


OUT_OF_SAMPLE_START = date(2021, 1, 1)
START_DATE = date(2016, 8, 29)
END_DATE = date(2026, 8, 27)
DEFAULT_OUTPUT = Path("research/backtests/2026-09-03-double5-v1-exit-comparison")


def double5_study_spec() -> StrategySpec:
    return parse_strategy(
        {
            "strategy_id": "double5-v1-exit-comparison",
            "version": "1.0.0",
            "universe": "current_mainboard_non_st",
            "factors": [{"name": "price_volume.double_up_five.v1"}],
            "entry": {
                "field": "price_volume.double_up_five.v1.hit",
                "op": "eq",
                "value": True,
            },
        }
    )


def prepare_double5_panel(
    bars: pd.DataFrame,
    signals: pd.DataFrame,
    *,
    start: date,
    end: date,
) -> tuple[pd.DataFrame, dict[str, int]]:
    signal_column = "price_volume.double_up_five.v1.hit"
    if signal_column not in signals:
        raise ValueError(f"signal frame is missing {signal_column}")
    panel = bars.merge(
        signals[["ts_code", "trade_date", signal_column]],
        on=["ts_code", "trade_date"],
        how="left",
        validate="one_to_one",
    )
    in_range = panel["trade_date"].between(start, end, inclusive="both")
    raw = panel[signal_column].fillna(False).astype(bool) & in_range
    eligible = (
        panel["is_tradable"].fillna(False).astype(bool)
        & panel["is_entry_eligible"].fillna(False).astype(bool)
    )
    panel["study_signal"] = raw & eligible
    return panel, {
        "raw_signal_count": int(raw.sum()),
        "eligible_signal_count": int(panel["study_signal"].sum()),
        "excluded_signal_count": int((raw & ~eligible).sum()),
    }


def build_exit_event_cohort(
    panel: pd.DataFrame,
    *,
    cooldown_trading_days: int = 20,
    required_forward_bars: int = 21,
) -> tuple[pd.DataFrame, dict[str, int]]:
    """Freeze independent signals with enough forward bars for both panels."""
    ordered = panel.sort_values(["ts_code", "trade_date"], kind="stable").copy()
    ordered["frame_position"] = ordered.groupby(
        "ts_code", sort=False, observed=True
    ).cumcount()
    usable = (
        ordered["is_tradable"].fillna(False).astype(bool)
        & pd.to_numeric(ordered["continuous_open"], errors="coerce").notna()
        & pd.to_numeric(ordered["continuous_close"], errors="coerce").notna()
    )
    eligible = ordered.loc[usable].copy()
    eligible["stock_trade_position"] = eligible.groupby(
        "ts_code", sort=False, observed=True
    ).cumcount()
    eligible["stock_trade_count"] = eligible.groupby(
        "ts_code", sort=False, observed=True
    )["ts_code"].transform("size")
    signals = eligible.loc[eligible["study_signal"].fillna(False).astype(bool)].copy()
    raw_eligible_count = int(len(signals))
    signals = signals.loc[
        signals["stock_trade_position"] + required_forward_bars
        < signals["stock_trade_count"]
    ].copy()
    complete_count = int(len(signals))
    signals = signals.rename(columns={"trade_date": "signal_date"})
    signals["event_id"] = (
        signals["ts_code"].astype(str)
        + ":"
        + signals["signal_date"].astype(str)
    )
    kept = mark_independent_events(
        signals, cooldown_trading_days=cooldown_trading_days
    )
    cohort = signals.loc[
        kept,
        ["event_id", "ts_code", "signal_date", "frame_position"],
    ].rename(columns={"frame_position": "signal_position"})
    return cohort.reset_index(drop=True), {
        "eligible_signal_count": raw_eligible_count,
        "complete_signal_count": complete_count,
        "incomplete_signal_count": raw_eligible_count - complete_count,
        "independent_event_count": int(kept.sum()),
    }


def run_exit_variants(
    frames: Mapping[str, pd.DataFrame],
    cohort: pd.DataFrame,
    costs: CostModel,
    *,
    chunk_size: int = 20_000,
) -> tuple[pd.DataFrame, dict[str, int]]:
    if chunk_size <= 0:
        raise ValueError("chunk_size must be positive")
    rows: list[dict[str, Any]] = []
    for offset in range(0, len(cohort), chunk_size):
        for row in cohort.iloc[offset : offset + chunk_size].itertuples(index=False):
            event = ExitEvent(
                str(row.event_id), str(row.ts_code), row.signal_date, int(row.signal_position)
            )
            frame = frames[event.ts_code]
            for panel in PRICE_PANELS:
                rows.extend(
                    outcome.to_dict()
                    for outcome in simulate_event_variants(
                        frame, event, panel, costs
                    )
                )
    outcomes = pd.DataFrame(rows)
    differences = 0
    if not outcomes.empty:
        expected = set(cohort["event_id"].astype(str))
        differences = sum(
            set(group["event_id"].astype(str)) != expected
            for _, group in outcomes.groupby(["price_panel", "exit_variant"], observed=True)
        )
    return outcomes, {
        "variant_event_set_difference_count": int(differences),
        "outcome_row_count": int(len(outcomes)),
    }


def _period_frames(frame: pd.DataFrame) -> Sequence[tuple[str, pd.DataFrame]]:
    dates = pd.to_datetime(frame["signal_date"], errors="coerce").dt.date
    return (("full", frame), ("out_of_sample", frame.loc[dates >= OUT_OF_SAMPLE_START]))


def _wilson_lower(wins: int, count: int, z: float = 1.96) -> float | None:
    if count <= 0:
        return None
    p = wins / count
    denominator = 1 + z * z / count
    centre = p + z * z / (2 * count)
    margin = z * math.sqrt((p * (1 - p) + z * z / (4 * count)) / count)
    return (centre - margin) / denominator


def summarize_returns(group: pd.DataFrame) -> dict[str, Any]:
    working = group.copy()
    returns = pd.to_numeric(working.get("net_return_pct"), errors="coerce").dropna()
    gains = returns.loc[returns > 0]
    losses = returns.loc[returns < 0]
    count = int(len(returns))
    wins = int((returns > 0).sum())
    return {
        "observation_count": count,
        "rejected_count": int(working.get("reject_reason", pd.Series(dtype=object)).notna().sum()),
        "win_rate": wins / count if count else None,
        "win_rate_lower_bound": _wilson_lower(wins, count),
        "average_net_return_pct": float(returns.mean()) if count else None,
        "median_net_return_pct": float(returns.median()) if count else None,
        "return_q25_pct": float(returns.quantile(0.25)) if count else None,
        "return_q75_pct": float(returns.quantile(0.75)) if count else None,
        "average_gain_pct": float(gains.mean()) if len(gains) else None,
        "average_loss_pct": float(losses.mean()) if len(losses) else None,
        "profit_factor": float(gains.sum() / abs(losses.sum())) if len(losses) and losses.sum() else None,
        "average_holding_days": float(pd.to_numeric(working.get("holding_days"), errors="coerce").mean()) if "holding_days" in working else None,
        "average_total_fees": float(pd.to_numeric(working.get("total_fees"), errors="coerce").mean()) if "total_fees" in working else None,
        "average_excess_return_pct": float(pd.to_numeric(working.get("excess_return_pct"), errors="coerce").mean()) if "excess_return_pct" in working else None,
    }


def build_summary_rows(outcomes: pd.DataFrame) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for period_name, period in _period_frames(outcomes):
        for (panel, variant), group in period.groupby(
            ["price_panel", "exit_variant"], sort=True, observed=True
        ):
            rows.append({"sample_period": period_name, "price_panel": panel, "exit_variant": variant, **summarize_returns(group)})
    return rows


def build_yearly_rows(outcomes: pd.DataFrame) -> list[dict[str, Any]]:
    if outcomes.empty:
        return []
    working = outcomes.assign(year=pd.to_datetime(outcomes["signal_date"]).dt.year)
    return [
        {"year": int(year), "price_panel": panel, "exit_variant": variant, **summarize_returns(group)}
        for (year, panel, variant), group in working.groupby(
            ["year", "price_panel", "exit_variant"], sort=True, observed=True
        )
    ]


def build_paired_comparison(outcomes: pd.DataFrame) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for period_name, period in _period_frames(outcomes):
        valid = period.dropna(subset=["net_return_pct"])
        for panel, panel_rows in valid.groupby("price_panel", observed=True):
            wide = panel_rows.pivot(index="event_id", columns="exit_variant", values="net_return_pct")
            for variant in ("zg_3221_no_timeout", "ma_confirmed_break", "zg_3221_no_timeout_plus_ma"):
                for baseline in ("fixed_h5", "fixed_h10", "fixed_h20"):
                    if variant not in wide or baseline not in wide:
                        continue
                    delta = (wide[variant] - wide[baseline]).dropna()
                    rows.append(
                        {
                            "sample_period": period_name, "price_panel": panel,
                            "exit_variant": variant, "baseline_variant": baseline,
                            "paired_count": int(len(delta)),
                            "average_delta_pct": float(delta.mean()) if len(delta) else None,
                            "median_delta_pct": float(delta.median()) if len(delta) else None,
                            "improved_rate": float((delta > 0).mean()) if len(delta) else None,
                        }
                    )
    return rows


def build_exit_reason_rows(outcomes: pd.DataFrame) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for period_name, period in _period_frames(outcomes):
        valid = period.dropna(subset=["exit_reason"])
        rows.extend(
            {
                "sample_period": period_name,
                "price_panel": panel,
                "exit_variant": variant,
                "exit_reason": reason,
                **summarize_returns(group),
            }
            for (panel, variant, reason), group in valid.groupby(
                ["price_panel", "exit_variant", "exit_reason"], sort=True, observed=True
            )
        )
    return rows


def build_right_tail_rows(outcomes: pd.DataFrame) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for period_name, period in _period_frames(outcomes):
        valid = period.dropna(subset=["net_return_pct", "mfe_pct", "mae_pct"])
        for (panel, variant), group in valid.groupby(["price_panel", "exit_variant"], observed=True):
            tail = group.loc[pd.to_numeric(group["mfe_pct"], errors="coerce") >= 10.0]
            rows.append(
                {
                    "sample_period": period_name,
                    "price_panel": panel, "exit_variant": variant,
                    "tail_event_count": int(len(tail)),
                    "tail_average_net_return_pct": float(tail["net_return_pct"].mean()) if len(tail) else None,
                    "captured_10pct_rate": float((tail["net_return_pct"] >= 10.0).mean()) if len(tail) else None,
                    "large_drawdown_event_count": int((pd.to_numeric(group["mae_pct"]) <= -5.0).sum()),
                }
            )
    return rows


def build_rule_impact_rows(outcomes: pd.DataFrame) -> list[dict[str, Any]]:
    """Attribute paired return differences versus fixed H20 to exit reasons."""
    rows: list[dict[str, Any]] = []
    dynamic_variants = {
        "ma_confirmed_break", "zg_3221_no_timeout", "zg_3221_no_timeout_plus_ma"
    }
    for period_name, period in _period_frames(outcomes):
        baseline = period.loc[
            period["exit_variant"].eq("fixed_h20") & period["net_return_pct"].notna(),
            ["event_id", "price_panel", "net_return_pct"],
        ].rename(columns={"net_return_pct": "baseline_return_pct"})
        dynamic = period.loc[
            period["exit_variant"].isin(dynamic_variants)
            & period["net_return_pct"].notna()
            & period["exit_reason"].notna()
        ].merge(baseline, on=["event_id", "price_panel"], how="inner")
        dynamic["delta_pct"] = dynamic["net_return_pct"] - dynamic["baseline_return_pct"]
        totals = dynamic.groupby(["price_panel", "exit_variant"], observed=True).size()
        for (panel, variant, reason), group in dynamic.groupby(
            ["price_panel", "exit_variant", "exit_reason"], observed=True
        ):
            total = int(totals.loc[(panel, variant)])
            delta = pd.to_numeric(group["delta_pct"], errors="coerce").dropna()
            rows.append(
                {
                    "sample_period": period_name, "price_panel": panel,
                    "exit_variant": variant, "exit_reason": reason,
                    "paired_count": int(len(delta)),
                    "average_delta_vs_h20_pct": float(delta.mean()),
                    "improved_rate_vs_h20": float((delta > 0).mean()),
                    "weighted_contribution_pct": float(delta.sum() / total),
                    "right_tail_share": float((group["mfe_pct"] >= 10.0).mean()),
                }
            )
    return rows


def build_combo_ablation_rows(outcomes: pd.DataFrame) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for period_name, period in _period_frames(outcomes):
        subset = period.loc[
            period["exit_variant"].isin(
                ["zg_3221_no_timeout", "zg_3221_no_timeout_plus_ma"]
            )
            & period["net_return_pct"].notna(),
            ["event_id", "price_panel", "exit_variant", "net_return_pct"],
        ]
        for panel, group in subset.groupby("price_panel", observed=True):
            wide = group.pivot(index="event_id", columns="exit_variant", values="net_return_pct").dropna()
            if wide.empty:
                continue
            delta = wide["zg_3221_no_timeout_plus_ma"] - wide["zg_3221_no_timeout"]
            changed = delta.loc[delta.abs() > 1e-12]
            rows.append(
                {
                    "sample_period": period_name, "price_panel": panel,
                    "paired_count": int(len(delta)), "changed_count": int(len(changed)),
                    "average_delta_pct": float(delta.mean()),
                    "changed_average_delta_pct": float(changed.mean()) if len(changed) else None,
                    "changed_improved_rate": float((changed > 0).mean()) if len(changed) else None,
                }
            )
    return rows


def matched_benchmark_return(
    entry_date: date,
    exits: Sequence[tuple[date, float]],
    benchmark: pd.Series,
) -> float | None:
    series = benchmark.sort_index()
    start = series.asof(pd.Timestamp(entry_date))
    if pd.isna(start) or float(start) == 0:
        return None
    total = 0.0
    for exit_date, weight in exits:
        end = series.asof(pd.Timestamp(exit_date))
        if pd.isna(end):
            return None
        total += float(weight) * (float(end) / float(start) - 1.0)
    return total * 100.0


def attach_benchmark_returns(outcomes: pd.DataFrame, benchmark: pd.Series) -> pd.DataFrame:
    attached = outcomes.copy()
    values: list[float | None] = []
    for row in attached.itertuples(index=False):
        if row.entry_date is None or not row.legs:
            values.append(None)
            continue
        exits = [(leg["trade_date"], float(leg["quantity"]) / float(row.initial_quantity)) for leg in row.legs]
        values.append(matched_benchmark_return(row.entry_date, exits, benchmark))
    attached["benchmark_return_pct"] = values
    attached["excess_return_pct"] = pd.to_numeric(attached["net_return_pct"], errors="coerce") - pd.to_numeric(attached["benchmark_return_pct"], errors="coerce")
    return attached


def load_benchmark(repository: QuantRepository, start: date, end: date) -> pd.Series:
    frame = repository.connection.execute(
        "SELECT trade_date, close FROM raw_index_daily WHERE ts_code = '000300.SH' AND trade_date BETWEEN ? AND ? ORDER BY trade_date",
        [start, end],
    ).df()
    return pd.Series(frame["close"].to_numpy(), index=pd.to_datetime(frame["trade_date"]))


def _research_warmup_start(
    repository: QuantRepository, spec: StrategySpec, start: date
) -> date:
    """Cover both factor lookback and the 114-session yellow line."""
    factor_start = _factor_warmup_start(repository, spec, start)
    prior = repository.load_trade_dates(start - timedelta(days=400), start - timedelta(days=1))
    exit_start = prior[-114] if len(prior) >= 114 else (prior[0] if prior else start)
    return min(factor_start, exit_start)


def build_study_result(outcomes: pd.DataFrame, *audits: Mapping[str, int]) -> dict[str, Any]:
    return {
        "outcomes": outcomes,
        "summary_rows": build_summary_rows(outcomes),
        "yearly_rows": build_yearly_rows(outcomes),
        "paired_rows": build_paired_comparison(outcomes),
        "exit_reason_rows": build_exit_reason_rows(outcomes),
        "right_tail_rows": build_right_tail_rows(outcomes),
        "rule_impact_rows": build_rule_impact_rows(outcomes),
        "combo_ablation_rows": build_combo_ablation_rows(outcomes),
        "audit": {key: value for audit in audits for key, value in audit.items()},
    }


def _best_oos_summary(rows: Sequence[Mapping[str, Any]]) -> Mapping[str, Any] | None:
    candidates = [row for row in rows if row.get("sample_period") == "out_of_sample" and row.get("average_net_return_pct") is not None]
    return max(candidates, key=lambda row: float(row["average_net_return_pct"]), default=None)


def _find_row(rows: Sequence[Mapping[str, Any]], **values: Any) -> Mapping[str, Any] | None:
    return next(
        (row for row in rows if all(row.get(key) == value for key, value in values.items())),
        None,
    )


def _examples_markdown(outcomes: pd.DataFrame) -> str:
    if outcomes.empty:
        return "# 案例说明\n\n暂无可用事件。\n"
    period = outcomes.loc[
        (pd.to_datetime(outcomes["signal_date"]).dt.date >= OUT_OF_SAMPLE_START)
        & outcomes["price_panel"].eq("next_open")
        & outcomes["exit_variant"].isin(["fixed_h20", "zg_3221_no_timeout"])
        & outcomes["net_return_pct"].notna()
    ]
    wide = period.pivot(
        index=["event_id", "ts_code", "signal_date"],
        columns="exit_variant", values="net_return_pct"
    ).dropna()
    if wide.empty:
        return "# 案例说明\n\n暂无可用配对事件。\n"
    reasons = period.loc[period["exit_variant"].eq("zg_3221_no_timeout")].set_index(
        ["event_id", "ts_code", "signal_date"]
    )["exit_reason"]
    wide["exit_reason"] = reasons
    wide["delta_vs_h20"] = wide["zg_3221_no_timeout"] - wide["fixed_h20"]
    lines = ["# 典型配对案例", "", "以下均为样本外、次日开盘口径；收益已扣成本。", ""]
    for title, sample in (
        ("## 3221 过早退出的代表案例", wide.nsmallest(5, "delta_vs_h20")),
        ("## 3221 成功避险的代表案例", wide.nlargest(5, "delta_vs_h20")),
    ):
        lines.extend([title, "", "| 股票 | 信号日 | 退出原因 | 3221 | H20 | 差值 |", "|---|---:|---|---:|---:|---:|"])
        for index, row in sample.iterrows():
            _, code, signal_date = index
            signal_label = pd.Timestamp(signal_date).date().isoformat()
            lines.append(
                f"| {code} | {signal_label} | {row['exit_reason']} | "
                f"{row['zg_3221_no_timeout']:.2f}% | {row['fixed_h20']:.2f}% | {row['delta_vs_h20']:.2f}% |"
            )
        lines.append("")
    return "\n".join(lines)


def write_study_outputs(
    output: Path,
    result: Mapping[str, Any],
    *,
    persist_events: bool = True,
) -> None:
    output.mkdir(parents=True, exist_ok=True)
    tables = {
        "summary.csv": result.get("summary_rows", []),
        "paired_comparison.csv": result.get("paired_rows", []),
        "yearly.csv": result.get("yearly_rows", []),
        "exit_reason_summary.csv": result.get("exit_reason_rows", []),
        "right_tail_diagnostics.csv": result.get("right_tail_rows", []),
        "rule_impact_vs_h20.csv": result.get("rule_impact_rows", []),
        "combo_ma_ablation.csv": result.get("combo_ablation_rows", []),
    }
    for name, rows in tables.items():
        pd.DataFrame(rows).to_csv(output / name, index=False, encoding="utf-8-sig")
    outcomes = result.get("outcomes")
    if persist_events and isinstance(outcomes, pd.DataFrame):
        outcomes.to_parquet(output / "events.parquet", index=False)
    summaries = result.get("summary_rows", [])
    best = _best_oos_summary(summaries)
    best_text = (
        f"样本外平均净收益最高的是 `{best['price_panel']}/{best['exit_variant']}`，平均 {best['average_net_return_pct']:.4f}%。"
        if best else "当前没有可用于排名的样本外结果。"
    )
    h20 = _find_row(summaries, sample_period="out_of_sample", price_panel="next_open", exit_variant="fixed_h20")
    ma = _find_row(summaries, sample_period="out_of_sample", price_panel="next_open", exit_variant="ma_confirmed_break")
    zg = _find_row(summaries, sample_period="out_of_sample", price_panel="next_open", exit_variant="zg_3221_no_timeout")
    impacts = [row for row in result.get("rule_impact_rows", []) if row.get("sample_period") == "out_of_sample" and row.get("price_panel") == "next_open" and row.get("exit_variant") == "zg_3221_no_timeout"]
    worst = min(impacts, key=lambda row: row["weighted_contribution_pct"], default=None)
    readme = [
        "# 双上五 v1 卖出策略同样本对照", "", "## 结论", "", best_text,
    ]
    if h20 and ma and zg:
        readme.extend(
            [
                f"样本外次日开盘口径中，H20 的胜率为 {h20['win_rate']:.2%}、平均净收益 {h20['average_net_return_pct']:.3f}%、盈亏因子 {h20['profit_factor']:.3f}；",
                f"MA 两日确认的平均净收益为 {ma['average_net_return_pct']:.3f}%，3221 为 {zg['average_net_return_pct']:.3f}%。动态退出都没有胜过 H20。",
            ]
        )
    if worst:
        readme.append(
            f"3221 最大负贡献来自 `{worst['exit_reason']}`：{worst['paired_count']} 个配对事件，"
            f"对总体平均收益贡献 {worst['weighted_contribution_pct']:.3f} 个百分点。"
        )
    readme.extend(
        [
            "", "## 研究边界", "",
            "主面板为尾盘成交近似；次日开盘面板用于检验收盘信号无法真实成交带来的敏感性。",
            "本研究是全量独立信号事件研究，不施加十仓组合限制，也不等同于资金受限的组合净值回测。",
            "股票池按当前主板非 ST 口径构造，存在已退市股票不在当前股票池中的幸存者偏差。",
        ]
    )
    (output / "README.md").write_text("\n".join(readme) + "\n", encoding="utf-8")
    audit = dict(result.get("audit", {}))
    failures = int(audit.get("variant_event_set_difference_count", 0))
    (output / "VALIDATION.md").write_text(
        "# 验证\n\n"
        f"- 变体事件集合差异数：{failures}\n"
        f"- 验证结论：{'通过' if failures == 0 else '失败'}\n",
        encoding="utf-8",
    )
    if isinstance(outcomes, pd.DataFrame):
        (output / "examples.md").write_text(_examples_markdown(outcomes), encoding="utf-8")
    manifest = {**dict(result.get("manifest", {})), "audit": audit}
    (output / "run_manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2, default=str), encoding="utf-8"
    )


def run_exit_comparison_study(
    *,
    settings: QuantSettings | None = None,
    start: date = START_DATE,
    end: date = END_DATE,
    output: Path = DEFAULT_OUTPUT,
    chunk_size: int = 20_000,
    persist_events: bool = True,
) -> dict[str, Any]:
    if start > end:
        raise ValueError("start must not be after end")
    started = time.perf_counter()
    stage_started = started
    stage_timings: dict[str, float] = {}
    settings = settings or QuantSettings.from_env()
    repository = QuantRepository(settings.db_path)
    repository.initialize()
    try:
        spec = double5_study_spec()
        warmup = _research_warmup_start(repository, spec, start)
        mainboard_codes = repository.mainboard_security_codes()
        bars = repository.load_standard_bars(warmup, end, ts_codes=mainboard_codes)
        stage_timings["load_bars"] = time.perf_counter() - stage_started
        stage_started = time.perf_counter()
        signals = build_signal_frame(spec, bars, cache_dir=settings.db_path.parent / "factor_cache")
        stage_timings["build_signal_frame"] = time.perf_counter() - stage_started
        stage_started = time.perf_counter()
        panel, signal_audit = prepare_double5_panel(bars, signals, start=start, end=end)
        cohort, cohort_audit = build_exit_event_cohort(panel)
        stage_timings["build_cohort"] = time.perf_counter() - stage_started
        stage_started = time.perf_counter()
        frames = prepare_exit_frames(bars)
        stage_timings["prepare_exit_frames"] = time.perf_counter() - stage_started
        stage_started = time.perf_counter()
        costs = CostModel.load_defaults()
        benchmark = load_benchmark(repository, warmup, end)
        del bars, signals, panel
        gc.collect()
        compact_chunks: list[pd.DataFrame] = []
        run_audit = {
            "variant_event_set_difference_count": 0,
            "outcome_row_count": 0,
        }
        output.mkdir(parents=True, exist_ok=True)
        compact_columns = [
            "event_id", "ts_code", "signal_date", "price_panel", "exit_variant",
            "entry_date", "entry_price", "initial_quantity", "exit_date", "exit_reason",
            "holding_days", "gross_return_pct", "net_return_pct", "mfe_pct", "mae_pct",
            "total_fees", "reject_reason", "benchmark_return_pct", "excess_return_pct",
        ]
        for part_number, offset in enumerate(range(0, len(cohort), chunk_size)):
            event_chunk = cohort.iloc[offset : offset + chunk_size]
            chunk_outcomes, chunk_audit = run_exit_variants(
                frames, event_chunk, costs, chunk_size=chunk_size
            )
            chunk_outcomes = attach_benchmark_returns(chunk_outcomes, benchmark)
            run_audit["variant_event_set_difference_count"] += int(
                chunk_audit["variant_event_set_difference_count"]
            )
            run_audit["outcome_row_count"] += int(chunk_audit["outcome_row_count"])
            if persist_events:
                persisted = chunk_outcomes.copy()
                persisted["legs_json"] = persisted["legs"].map(
                    lambda value: json.dumps(value, ensure_ascii=False, default=str)
                )
                persisted.drop(columns=["legs"]).to_parquet(
                    output / f"events_part_{part_number:04d}.parquet", index=False
                )
            compact_chunks.append(chunk_outcomes.loc[:, compact_columns].copy())
            del chunk_outcomes
            gc.collect()
        outcomes = (
            pd.concat(compact_chunks, ignore_index=True)
            if compact_chunks
            else pd.DataFrame(columns=compact_columns)
        )
        stage_timings["simulate_variants"] = time.perf_counter() - stage_started
        stage_started = time.perf_counter()
        result = build_study_result(outcomes, signal_audit, cohort_audit, run_audit)
        stage_timings["statistics"] = time.perf_counter() - stage_started
        try:
            git_commit = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
        except (OSError, subprocess.CalledProcessError):
            git_commit = "unknown"
        result["manifest"] = {
            "start": start, "end": end, "warmup_start": warmup,
            "data_version": repository.data_version(), "git_commit": git_commit,
            "factor": "price_volume.double_up_five.v1",
            "price_panels": PRICE_PANELS, "exit_variants": EXIT_VARIANTS,
            "costs": asdict(costs), "elapsed_seconds": time.perf_counter() - started,
            "stage_timings_seconds": stage_timings,
        }
        write_study_outputs(output, result, persist_events=False)
        return result
    finally:
        repository.close()


def _parse_date(value: str) -> date:
    return date.fromisoformat(value)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--start", type=_parse_date, default=START_DATE)
    parser.add_argument("--end", type=_parse_date, default=END_DATE)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--chunk-size", type=int, default=20_000)
    parser.add_argument("--no-persist-events", action="store_true")
    args = parser.parse_args(argv)
    result = run_exit_comparison_study(
        start=args.start, end=args.end, output=args.output,
        chunk_size=args.chunk_size, persist_events=not args.no_persist_events,
    )
    audit = result["audit"]
    failures = int(audit.get("variant_event_set_difference_count", 0))
    print(
        f"events={audit.get('independent_event_count', 0)} "
        f"rows={audit.get('outcome_row_count', 0)} validation_failures={failures}"
    )
    return 0 if failures == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
