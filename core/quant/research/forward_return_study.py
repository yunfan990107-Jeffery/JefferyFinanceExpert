"""Orchestration helpers for the four-factor forward-return study."""
from __future__ import annotations

import argparse
import gc
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from core.quant.config import QuantSettings
from core.quant.data.repository import QuantRepository
from core.quant.research.forward_returns import (
    HORIZONS,
    PRICE_BASES,
    build_forward_events,
    mark_independent_events,
    passes_forward_gate,
    summarize_event_group,
)
from core.quant.service import _factor_warmup_start
from core.quant.strategy.evaluator import build_signal_frame
from core.quant.strategy.loader import parse_strategy
from core.quant.strategy.models import StrategySpec


OUT_OF_SAMPLE_START = date(2021, 1, 1)
START_DATE = date(2016, 8, 29)
END_DATE = date(2026, 8, 27)
DEFAULT_OUTPUT = Path(
    "research/backtests/2026-09-03-entry-signal-forward-return-study"
)
BASELINE_COMPARISON = Path(
    "research/backtests/2026-09-02-b1v3-double5v2-event-study/comparison.csv"
)
GROUP_COLUMNS = ("factor_ref", "event_view", "price_basis", "horizon")


@dataclass(frozen=True)
class FactorStudySpec:
    factor_ref: str
    signal_column: str
    score_column: str
    feature_columns: tuple[str, ...] = ()


def factor_study_specs() -> tuple[FactorStudySpec, ...]:
    return (
        FactorStudySpec(
            "zg.b1.v2",
            "zg.b1.v2.entry_hit",
            "zg.b1.v2.score_0_100",
        ),
        FactorStudySpec(
            "zg.b1.v3",
            "zg.b1.v3.entry_hit",
            "zg.b1.v3.score_0_100",
            (
                "zg.b1.v3.impulse_gain_pct",
                "zg.b1.v3.up_down_volume_ratio",
                "zg.b1.v3.retracement_ratio",
                "zg.b1.v3.pullback_volume_ratio",
            ),
        ),
        FactorStudySpec(
            "price_volume.double_up_five.v1",
            "price_volume.double_up_five.v1.hit",
            "price_volume.double_up_five.v1.score_0_100",
        ),
        FactorStudySpec(
            "price_volume.double_up_five.v2",
            "price_volume.double_up_five.v2.entry_hit",
            "price_volume.double_up_five.v2.score_0_100",
            (
                "price_volume.double_up_five.v2.volume_ratio_vs_prior_5",
                "price_volume.double_up_five.v2.daily_return_pct",
            ),
        ),
    )


def shared_factor_spec() -> StrategySpec:
    specs = factor_study_specs()
    return parse_strategy(
        {
            "strategy_id": "entry-forward-return-shared-factors",
            "version": "1.0.0",
            "universe": "current_mainboard_non_st",
            "factors": [{"name": item.factor_ref} for item in specs],
            "entry": {"field": specs[0].signal_column, "op": "eq", "value": True},
        }
    )


def _single_factor_spec(study: FactorStudySpec) -> StrategySpec:
    return parse_strategy(
        {
            "strategy_id": f"entry-forward-{study.factor_ref.replace('.', '-')}",
            "version": "1.0.0",
            "universe": "current_mainboard_non_st",
            "factors": [{"name": study.factor_ref}],
            "entry": {"field": study.signal_column, "op": "eq", "value": True},
        }
    )


def prepare_factor_bars(
    bars: pd.DataFrame,
    signal_frame: pd.DataFrame,
    spec: FactorStudySpec,
    *,
    start: date,
    end: date,
) -> tuple[pd.DataFrame, dict[str, Any]]:
    """Join one factor to bars and mark eligible in-sample study signals."""
    factor_columns = [spec.signal_column, spec.score_column, *spec.feature_columns]
    available = [column for column in factor_columns if column in signal_frame]
    factor_slice = signal_frame.loc[
        :, ["ts_code", "trade_date", *available]
    ].copy()
    panel = bars.merge(
        factor_slice,
        on=["ts_code", "trade_date"],
        how="left",
        validate="one_to_one",
    )
    if spec.signal_column not in panel:
        raise ValueError(f"signal frame is missing {spec.signal_column}")
    in_sample = panel["trade_date"].between(start, end, inclusive="both")
    raw_signal = panel[spec.signal_column].fillna(False).astype(bool) & in_sample
    eligible = (
        panel["is_tradable"].fillna(False).astype(bool)
        & panel["is_entry_eligible"].fillna(False).astype(bool)
    )
    panel["study_signal"] = raw_signal & eligible
    for column in spec.feature_columns:
        if column in panel:
            panel[column.rsplit(".", 1)[-1]] = panel[column]
    raw_count = int(raw_signal.sum())
    eligible_count = int(panel["study_signal"].sum())
    signal_codes = panel.loc[panel["study_signal"], "ts_code"].unique()
    panel = panel.loc[panel["ts_code"].isin(signal_codes)].copy()
    return panel, {
        "factor_ref": spec.factor_ref,
        "raw_signal_count": raw_count,
        "eligible_signal_count": eligible_count,
        "excluded_signal_count": raw_count - eligible_count,
    }


def expand_event_views(
    events: pd.DataFrame,
    *,
    cooldown_trading_days: int = 20,
) -> pd.DataFrame:
    """Return raw labels plus the primary cooldown-deduplicated view."""
    if events.empty:
        return events.assign(event_view=pd.Series(dtype="object"))
    raw = events.copy()
    raw["event_view"] = "raw"
    independent = events.loc[
        mark_independent_events(
            events,
            cooldown_trading_days=cooldown_trading_days,
        )
    ].copy()
    independent["event_view"] = "independent"
    return pd.concat([raw, independent], ignore_index=True)


def _period_frames(group: pd.DataFrame) -> tuple[tuple[str, pd.DataFrame], ...]:
    dates = pd.to_datetime(group["signal_date"], errors="coerce").dt.date
    return (
        ("full", group),
        ("out_of_sample", group.loc[dates >= OUT_OF_SAMPLE_START]),
    )


def _group_items(events: pd.DataFrame):
    missing = [column for column in GROUP_COLUMNS if column not in events]
    if missing:
        raise ValueError(f"missing study grouping columns: {missing}")
    return events.groupby(list(GROUP_COLUMNS), sort=True, observed=True, dropna=False)


def build_summary_rows(events: pd.DataFrame) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for keys, group in _group_items(events):
        dimensions = dict(zip(GROUP_COLUMNS, keys))
        for sample_period, period in _period_frames(group):
            rows.append(
                {
                    **dimensions,
                    "sample_period": sample_period,
                    **summarize_event_group(period),
                }
            )
    return rows


def build_yearly_rows(events: pd.DataFrame) -> list[dict[str, Any]]:
    working = events.copy()
    working["year"] = pd.to_datetime(
        working["signal_date"], errors="coerce"
    ).dt.year.astype("Int64")
    rows: list[dict[str, Any]] = []
    columns = [*GROUP_COLUMNS, "year"]
    for keys, group in working.dropna(subset=["year"]).groupby(
        columns, sort=True, observed=True, dropna=False
    ):
        rows.append(
            {
                **dict(zip(columns, keys)),
                **summarize_event_group(group),
            }
        )
    return rows


def build_score_decile_rows(events: pd.DataFrame) -> list[dict[str, Any]]:
    if "signal_score" not in events:
        return []
    rows: list[dict[str, Any]] = []
    for keys, group in _group_items(events):
        dimensions = dict(zip(GROUP_COLUMNS, keys))
        for sample_period, period in _period_frames(group):
            valid = period.loc[
                pd.to_numeric(period["signal_score"], errors="coerce").notna()
            ].copy()
            unique_count = valid["signal_score"].nunique(dropna=True)
            bin_count = min(10, len(valid), unique_count)
            if bin_count < 2:
                continue
            ranks = pd.to_numeric(valid["signal_score"], errors="coerce").rank(
                method="first"
            )
            valid["score_decile"] = pd.qcut(
                ranks,
                q=bin_count,
                labels=range(1, bin_count + 1),
                duplicates="drop",
            ).astype(int)
            for decile, members in valid.groupby(
                "score_decile", sort=True, observed=True
            ):
                rows.append(
                    {
                        **dimensions,
                        "sample_period": sample_period,
                        "score_decile": int(decile),
                        "score_min": float(members["signal_score"].min()),
                        "score_max": float(members["signal_score"].max()),
                        **summarize_event_group(members),
                    }
                )
    return rows


FEATURE_BINS: dict[str, dict[str, tuple[float, ...]]] = {
    "price_volume.double_up_five.v2": {
        "volume_ratio_vs_prior_5": (1.0, 1.2, 1.5, 2.0, 3.0, np.inf),
        "daily_return_pct": (1.0, 2.0, 3.0, 4.0, 5.000001),
    },
    "zg.b1.v3": {
        "impulse_gain_pct": (12.0, 15.0, 20.0, 30.0, np.inf),
        "up_down_volume_ratio": (1.2, 1.5, 2.0, 3.0, np.inf),
        "retracement_ratio": (0.15, 0.25, 0.35, 0.500001),
        "pullback_volume_ratio": (0.0, 0.4, 0.55, 0.700001),
    },
}


def build_feature_segment_rows(events: pd.DataFrame) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for keys, group in _group_items(events):
        dimensions = dict(zip(GROUP_COLUMNS, keys))
        factor_ref = str(dimensions["factor_ref"])
        features = FEATURE_BINS.get(factor_ref, {})
        for sample_period, period in _period_frames(group):
            for feature, edges in features.items():
                if feature not in period:
                    continue
                valid = period.loc[
                    pd.to_numeric(period[feature], errors="coerce").notna()
                ].copy()
                if valid.empty:
                    continue
                valid["segment"] = pd.cut(
                    pd.to_numeric(valid[feature], errors="coerce"),
                    bins=edges,
                    right=False,
                    include_lowest=True,
                )
                for segment, members in valid.dropna(subset=["segment"]).groupby(
                    "segment", sort=True, observed=True
                ):
                    rows.append(
                        {
                            **dimensions,
                            "sample_period": sample_period,
                            "feature": feature,
                            "segment": str(segment),
                            **summarize_event_group(members),
                        }
                    )
    return rows


def audit_event_frame(events: pd.DataFrame) -> dict[str, int]:
    """Count temporal and independent-event invariant violations."""
    if events.empty:
        return {
            "date_error_count": 0,
            "independent_cooldown_error_count": 0,
            "zero_filled_tail_count": 0,
        }
    signal_dates = pd.to_datetime(events["signal_date"], errors="coerce")
    entry_dates = pd.to_datetime(events["entry_date"], errors="coerce")
    target_dates = pd.to_datetime(events["target_date"], errors="coerce")
    next_open = events["price_basis"].eq("next_open")
    entry_order_error = (next_open & (entry_dates <= signal_dates)) | (
        ~next_open & (entry_dates != signal_dates)
    )
    target_order_error = target_dates < entry_dates
    missing_date = signal_dates.isna() | entry_dates.isna() | target_dates.isna()
    date_errors = int((entry_order_error | target_order_error | missing_date).sum())

    independent = events.loc[events["event_view"].eq("independent")].drop_duplicates(
        ["ts_code", "signal_date"]
    )
    cooldown_errors = 0
    for _, group in independent.sort_values(
        ["ts_code", "stock_trade_position"], kind="stable"
    ).groupby("ts_code", sort=False, observed=True):
        positions = pd.to_numeric(
            group["stock_trade_position"], errors="coerce"
        ).dropna()
        cooldown_errors += int((positions.diff().dropna() < 20).sum())

    zero_filled_tail = int(
        (
            events["target_date"].isna()
            & pd.to_numeric(events["return_pct"], errors="coerce").eq(0.0)
        ).sum()
    )
    return {
        "date_error_count": date_errors,
        "independent_cooldown_error_count": cooldown_errors,
        "zero_filled_tail_count": zero_filled_tail,
    }


def analyze_factor_panel(
    panel: pd.DataFrame,
    spec: FactorStudySpec,
    *,
    output: Path | None = None,
    horizons: tuple[int, ...] = HORIZONS,
    price_bases: tuple[str, ...] = PRICE_BASES,
    persist_events: bool = False,
    show_progress: bool = False,
) -> dict[str, Any]:
    """Analyze one factor in bounded horizon/basis chunks."""
    summary_rows: list[dict[str, Any]] = []
    yearly_rows: list[dict[str, Any]] = []
    score_rows: list[dict[str, Any]] = []
    feature_rows: list[dict[str, Any]] = []
    case_frames: list[pd.DataFrame] = []
    aggregate_audit = {
        "date_error_count": 0,
        "independent_cooldown_error_count": 0,
        "zero_filled_tail_count": 0,
    }
    feature_names = tuple(column.rsplit(".", 1)[-1] for column in spec.feature_columns)
    max_horizon = max(horizons)
    for horizon in sorted(set(horizons)):
        for price_basis in dict.fromkeys(price_bases):
            if show_progress:
                print(
                    f"[forward] {spec.factor_ref} {price_basis} h={horizon}",
                    flush=True,
                )
            events = build_forward_events(
                panel,
                signal_column="study_signal",
                score_column=spec.score_column,
                horizons=(horizon,),
                price_bases=(price_basis,),
                metadata_columns=feature_names,
            )
            events.insert(0, "factor_ref", spec.factor_ref)
            if persist_events and output is not None:
                output.mkdir(parents=True, exist_ok=True)
                events.to_parquet(
                    output / f"events_{price_basis}_h{horizon}.parquet",
                    index=False,
                    compression="zstd",
                )
            expanded = expand_event_views(events)
            summary_rows.extend(build_summary_rows(expanded))
            yearly_rows.extend(build_yearly_rows(expanded))
            score_rows.extend(build_score_decile_rows(expanded))
            feature_rows.extend(build_feature_segment_rows(expanded))
            chunk_audit = audit_event_frame(expanded)
            for key, value in chunk_audit.items():
                aggregate_audit[key] += value
            if horizon == max_horizon:
                case_frames.append(
                    expanded.loc[expanded["event_view"].eq("independent")].copy()
                )
    case_source = (
        pd.concat(case_frames, ignore_index=True)
        if case_frames
        else pd.DataFrame()
    )
    return {
        "summary_rows": summary_rows,
        "yearly_rows": yearly_rows,
        "score_rows": score_rows,
        "feature_rows": feature_rows,
        "cases": select_cases(case_source),
        "audit": aggregate_audit,
    }


def signal_prefix_difference_count(
    full_frame: pd.DataFrame,
    truncated_frame: pd.DataFrame,
    spec: FactorStudySpec,
    *,
    start: date,
    cutoff: date,
) -> int:
    """Count signal changes before a cutoff after truncating future bars."""
    key = ["ts_code", "trade_date"]

    def selected(frame: pd.DataFrame, name: str) -> pd.DataFrame:
        period = frame["trade_date"].between(start, cutoff, inclusive="both")
        return frame.loc[period, [*key, spec.signal_column]].rename(
            columns={spec.signal_column: name}
        )

    joined = selected(full_frame, "full_signal").merge(
        selected(truncated_frame, "truncated_signal"),
        on=key,
        how="outer",
        validate="one_to_one",
    )
    full = joined["full_signal"].fillna(False).astype(bool)
    truncated = joined["truncated_signal"].fillna(False).astype(bool)
    return int((full != truncated).sum())


def baseline_signal_validation_rows(
    signal_audits: list[dict[str, Any]],
    baseline_path: Path = BASELINE_COMPARISON,
) -> list[dict[str, Any]]:
    """Compare raw factor hits with the preceding reversal study."""
    if not Path(baseline_path).exists():
        return [
            {
                "check": "raw_signal_parity",
                "factor_ref": audit["factor_ref"],
                "expected_count": None,
                "actual_count": int(audit["raw_signal_count"]),
                "error_count": 1,
                "passed": False,
            }
            for audit in signal_audits
        ]
    baseline = pd.read_csv(baseline_path)
    expected: dict[str, int] = {}
    for factor_ref, group in baseline.groupby("buy_factor", sort=False):
        counts = {
            int(round(float(value)))
            for value in group["signal_count"].dropna().tolist()
        }
        if len(counts) == 1:
            expected[str(factor_ref)] = counts.pop()
    rows = []
    for audit in signal_audits:
        factor_ref = str(audit["factor_ref"])
        actual = int(audit["raw_signal_count"])
        wanted = expected.get(factor_ref)
        error_count = 1 if wanted is None else abs(actual - wanted)
        rows.append(
            {
                "check": "raw_signal_parity",
                "factor_ref": factor_ref,
                "expected_count": wanted,
                "actual_count": actual,
                "error_count": error_count,
                "passed": error_count == 0,
            }
        )
    return rows


def _metric(value: Any, *, percent: bool = False) -> str:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return "—"
    if not np.isfinite(number):
        return "—"
    return f"{number:.2%}" if percent else f"{number:.4f}"


def build_readme(
    summary_rows: list[dict[str, Any]],
    *,
    start: date,
    end: date,
    exit_baseline: dict[str, dict[str, float]] | None = None,
) -> str:
    """Build an evidence-first summary using only independent OOS labels."""
    primary = [
        row
        for row in summary_rows
        if row.get("event_view") == "independent"
        and row.get("sample_period") == "out_of_sample"
    ]
    lines = [
        "# 入场信号裸收益诊断",
        "",
        f"样本期：{start.isoformat()} 至 {end.isoformat()}；样本外从 "
        f"{OUT_OF_SAMPLE_START.isoformat()} 开始。收益使用连续复权 OHLC，未扣交易成本。",
        "",
        "主结论只使用同股票 20 个交易日冷却后的独立事件。信号收盘是信号质量观察，次日首个可交易开盘是主要可执行近似；本研究完全移除了 3221、S1、白黄线破位等卖出规则。",
        "",
        "## 结论",
        "",
    ]
    for spec in factor_study_specs():
        factor_rows = [row for row in primary if row.get("factor_ref") == spec.factor_ref]
        close_rows = [row for row in factor_rows if row.get("price_basis") == "signal_close"]
        open_rows = [row for row in factor_rows if row.get("price_basis") == "next_open"]

        def positive_count(rows: list[dict[str, Any]]) -> int:
            return sum(
                float(row.get("average_return_pct") or 0.0) > 0.0
                for row in rows
                if int(row.get("observation_count") or 0) >= 100
            )

        close_positive = positive_count(close_rows)
        open_positive = positive_count(open_rows)
        close_usable = sum(int(row.get("observation_count") or 0) >= 100 for row in close_rows)
        open_usable = sum(int(row.get("observation_count") or 0) >= 100 for row in open_rows)
        if (
            close_usable > 0
            and open_usable > 0
            and close_positive * 2 < close_usable
            and open_positive * 2 < open_usable
        ):
            conclusion = "多数周期在两种基准下均为负，入场信号本身需要重构。"
        elif (
            close_usable > 0
            and open_usable > 0
            and close_positive * 2 >= close_usable
            and open_positive * 2 >= open_usable
        ):
            conclusion = (
                "多数周期在两种基准下均为正，具备正向毛收益优势；"
                "但尚不能等同于扣费后的超额收益。"
            )
        elif (
            close_usable > 0
            and open_usable > 0
            and close_positive * 2 >= close_usable
            and open_positive * 2 < open_usable
        ):
            conclusion = "信号收盘较强但次日开盘转弱，主要矛盾是隔夜跳空与执行时滞。"
        else:
            conclusion = "不同周期结果混合，尚未形成稳定、可复现的入场优势。"
        passed = sorted(
            int(row["horizon"])
            for row in open_rows
            if passes_forward_gate(row)
        )
        gate_text = (
            f"通过严格门槛的次日开盘周期：{', '.join(map(str, passed))} 日。"
            if passed
            else "没有次日开盘周期通过严格门槛。"
        )
        exit_text = ""
        baseline = (exit_baseline or {}).get(spec.factor_ref)
        if (
            baseline is not None
            and baseline.get("average_return_pct", 0.0) < 0.0
            and passed
        ):
            exit_text = (
                f" 对照 3221 的样本外平均收益为 "
                f"{baseline['average_return_pct']:.4f}%、盈亏因子 "
                f"{baseline['profit_factor']:.4f}，应优先检查卖出体系；"
                "两项研究事件口径不同，不能把差额直接解释成卖出损失。"
            )
        lines.append(
            f"- **{spec.factor_ref}**：{conclusion}{gate_text}{exit_text}"
        )

    lines.extend(
        [
            "",
            "## 样本外独立事件明细",
            "",
            "| 因子 | 基准 | 周期 | 样本数 | 胜率 | 平均收益% | 盈亏因子 | MFE% | MAE% |",
            "|---|---:|---:|---:|---:|---:|---:|---:|---:|",
        ]
    )
    for row in sorted(
        primary,
        key=lambda item: (
            str(item.get("factor_ref")),
            str(item.get("price_basis")),
            int(item.get("horizon") or 0),
        ),
    ):
        lines.append(
            f"| {row['factor_ref']} | {row['price_basis']} | {row['horizon']} | "
            f"{int(row.get('observation_count') or 0)} | {_metric(row.get('win_rate'), percent=True)} | "
            f"{_metric(row.get('average_return_pct'))} | {_metric(row.get('profit_factor'))} | "
            f"{_metric(row.get('average_mfe_pct'))} | {_metric(row.get('average_mae_pct'))} |"
        )
    lines.extend(
        [
            "",
            "## 解释边界",
            "",
            "- 这是信号事件研究，不是带资金、仓位和费用约束的组合净值回测。",
            "- 日线无法判断同一根 K 线内先到 +3% 还是 -3%，因此单列 `ambiguous_same_bar`。",
            "- 个别小样本分层为正不能视为有效优势；参数仍保持事前固定，没有按结果寻优。",
            "- 若裸收益为正而既有 3221 回测为负，下一步才应优先重构卖出体系。",
            "",
        ]
    )
    return "\n".join(lines)


def load_exit_baseline(
    path: Path = BASELINE_COMPARISON,
) -> dict[str, dict[str, float]]:
    """Load the comparable next-open 3221 results from the prior study."""
    if not Path(path).exists():
        return {}
    frame = pd.read_csv(path)
    frame = frame.loc[frame["strategy_id"].astype(str).str.endswith("__next_open")]
    result: dict[str, dict[str, float]] = {}
    for row in frame.to_dict(orient="records"):
        result[str(row["buy_factor"])] = {
            "average_return_pct": float(row["oos_average_event_return"]),
            "profit_factor": float(row["oos_event_profit_factor"]),
            "average_holding_days": float(row["oos_average_holding_days"]),
        }
    return result


def build_validation_markdown(
    validation_rows: list[dict[str, Any]],
    signal_audits: list[dict[str, Any]],
    *,
    cutoff: date,
) -> str:
    lines = [
        "# 验证记录",
        "",
        f"截断一致性检查截止日：{cutoff.isoformat()}。",
        "",
        "## 信号计数",
        "",
    ]
    for audit in signal_audits:
        lines.append(
            f"- {audit['factor_ref']}：原始 {audit['raw_signal_count']}，合格 "
            f"{audit['eligible_signal_count']}，股票池/可交易约束排除 "
            f"{audit['excluded_signal_count']}。"
        )
    lines.extend(["", "## 审计项", ""])
    for row in validation_rows:
        state = "通过" if bool(row.get("passed")) else "失败"
        detail = ", ".join(
            f"{key}={value}"
            for key, value in row.items()
            if key not in {"check", "passed"}
        )
        lines.append(f"- {row.get('check')}：{state}；{detail}")
    lines.extend(
        [
            "",
            "未来收益只用于标签，没有回写因子输入。周期不足的尾部事件不生成标签，也不补零。",
            "",
        ]
    )
    return "\n".join(lines)


def run_forward_return_study(
    *,
    settings: QuantSettings | None = None,
    start: date = START_DATE,
    end: date = END_DATE,
    output: Path = DEFAULT_OUTPUT,
    persist_events: bool = True,
) -> dict[str, Any]:
    """Run the complete four-factor, two-basis forward-return study."""
    if start > end:
        raise ValueError("start must not be after end")
    settings = settings or QuantSettings.from_env()
    output = Path(output)
    output.mkdir(parents=True, exist_ok=True)
    repository = QuantRepository(settings.db_path)
    repository.initialize()
    try:
        master_spec = shared_factor_spec()
        warmup_start = _factor_warmup_start(repository, master_spec, start)
        print(f"[forward] loading bars {warmup_start}..{end}", flush=True)
        factor_bars = repository.load_standard_bars(warmup_start, end)
        if factor_bars.empty:
            raise ValueError("standard bar repository returned no data")
        cache_dir = settings.db_path.parent / "factor_cache"
        trade_dates = repository.load_trade_dates(start, end)
        cutoff = (
            trade_dates[-101]
            if len(trade_dates) > 100
            else (
                trade_dates[max(0, len(trade_dates) // 2 - 1)]
                if trade_dates
                else end
            )
        )
        truncated_bars = factor_bars.loc[factor_bars["trade_date"] <= cutoff]

        summary_rows: list[dict[str, Any]] = []
        yearly_rows: list[dict[str, Any]] = []
        score_rows: list[dict[str, Any]] = []
        feature_rows: list[dict[str, Any]] = []
        signal_audits: list[dict[str, Any]] = []
        validation_rows: list[dict[str, Any]] = []
        cases_by_factor: dict[str, pd.DataFrame] = {}

        for index, factor_spec in enumerate(factor_study_specs(), 1):
            print(
                f"[forward] factor {index}/4 {factor_spec.factor_ref}",
                flush=True,
            )
            runtime_spec = _single_factor_spec(factor_spec)
            signal_frame = build_signal_frame(
                runtime_spec,
                factor_bars,
                cache_dir=cache_dir,
            )
            full_signal_prefix = signal_frame.loc[
                :, ["ts_code", "trade_date", factor_spec.signal_column]
            ].copy()
            panel, signal_audit = prepare_factor_bars(
                factor_bars,
                signal_frame,
                factor_spec,
                start=start,
                end=end,
            )
            del signal_frame
            gc.collect()
            signal_audits.append(signal_audit)
            factor_output = output / factor_spec.factor_ref.replace(".", "_")
            analysis = analyze_factor_panel(
                panel,
                factor_spec,
                output=factor_output,
                persist_events=persist_events,
                show_progress=True,
            )
            summary_rows.extend(analysis["summary_rows"])
            yearly_rows.extend(analysis["yearly_rows"])
            score_rows.extend(analysis["score_rows"])
            feature_rows.extend(analysis["feature_rows"])
            cases_by_factor[factor_spec.factor_ref] = analysis["cases"]
            event_audit = analysis["audit"]
            for check, error_count in event_audit.items():
                validation_rows.append(
                    {
                        "check": check,
                        "factor_ref": factor_spec.factor_ref,
                        "error_count": int(error_count),
                        "passed": int(error_count) == 0,
                    }
                )
            raw_full = [
                row
                for row in analysis["summary_rows"]
                if row["event_view"] == "raw" and row["sample_period"] == "full"
            ]
            for row in raw_full:
                excluded_tail = signal_audit["eligible_signal_count"] - int(
                    row["observation_count"]
                )
                validation_rows.append(
                    {
                        "check": "incomplete_horizon_excluded",
                        "factor_ref": factor_spec.factor_ref,
                        "price_basis": row["price_basis"],
                        "horizon": row["horizon"],
                        "excluded_count": excluded_tail,
                        "error_count": max(0, -excluded_tail),
                        "passed": excluded_tail >= 0,
                    }
                )
            del panel, analysis
            gc.collect()

            print(
                f"[forward] checking {factor_spec.factor_ref} signal truncation at {cutoff}",
                flush=True,
            )
            truncated_signals = build_signal_frame(
                runtime_spec,
                truncated_bars,
                cache_dir=cache_dir,
            )
            differences = signal_prefix_difference_count(
                full_signal_prefix,
                truncated_signals,
                factor_spec,
                start=start,
                cutoff=cutoff,
            )
            validation_rows.append(
                {
                    "check": "signal_prefix_stability",
                    "factor_ref": factor_spec.factor_ref,
                    "cutoff": cutoff.isoformat(),
                    "error_count": differences,
                    "passed": differences == 0,
                }
            )
            del full_signal_prefix, truncated_signals
            gc.collect()

        if start == START_DATE and end == END_DATE:
            validation_rows.extend(
                baseline_signal_validation_rows(signal_audits, BASELINE_COMPARISON)
            )

        readme = build_readme(
            summary_rows,
            start=start,
            end=end,
            exit_baseline=load_exit_baseline(BASELINE_COMPARISON),
        )
        validation = build_validation_markdown(
            validation_rows,
            signal_audits,
            cutoff=cutoff,
        )
        write_study_outputs(
            output,
            summary_rows=summary_rows,
            yearly_rows=yearly_rows,
            score_rows=score_rows,
            feature_rows=feature_rows,
            validation_rows=validation_rows,
            cases_by_factor=cases_by_factor,
            readme=readme,
            validation=validation,
        )
        failures = sum(not bool(row.get("passed")) for row in validation_rows)
        print(
            f"[forward] complete: {output} validation_failures={failures}",
            flush=True,
        )
        return {
            "output": output,
            "signal_audits": signal_audits,
            "validation_rows": validation_rows,
            "summary_rows": summary_rows,
        }
    finally:
        repository.close()


def select_cases(events: pd.DataFrame, *, per_group: int = 10) -> pd.DataFrame:
    """Select deterministic best, worst and most recent examples."""
    if events.empty or per_group <= 0:
        return events.head(0).assign(case_type=pd.Series(dtype="object"))
    keys = ["return_pct", "signal_date", "event_id"]
    ascending = events.sort_values(keys, ascending=[True, True, True], kind="stable")
    descending = events.sort_values(
        keys, ascending=[False, False, True], kind="stable"
    )
    recent = events.sort_values(
        ["signal_date", "event_id"], ascending=[False, True], kind="stable"
    )
    pieces = []
    for case_type, frame in (
        ("worst", ascending.head(per_group)),
        ("best", descending.head(per_group)),
        ("recent", recent.head(per_group)),
    ):
        pieces.append(frame.assign(case_type=case_type))
    return pd.concat(pieces, ignore_index=True)


def _write_rows(path: Path, rows: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    frame = pd.DataFrame(rows)
    if not frame.empty:
        frame = frame.sort_values(list(frame.columns[: min(5, len(frame.columns))]), kind="stable")
    frame.to_csv(path, index=False, encoding="utf-8-sig", float_format="%.8f")


def write_study_outputs(
    output: Path,
    *,
    summary_rows: list[dict[str, Any]],
    yearly_rows: list[dict[str, Any]],
    score_rows: list[dict[str, Any]],
    feature_rows: list[dict[str, Any]],
    validation_rows: list[dict[str, Any]],
    cases_by_factor: dict[str, pd.DataFrame],
    readme: str,
    validation: str,
) -> None:
    """Write stable, lightweight research artifacts."""
    output = Path(output)
    output.mkdir(parents=True, exist_ok=True)
    _write_rows(output / "summary.csv", summary_rows)
    _write_rows(output / "yearly.csv", yearly_rows)
    _write_rows(output / "score_deciles.csv", score_rows)
    _write_rows(output / "feature_segments.csv", feature_rows)
    (output / "README.md").write_text(readme, encoding="utf-8")
    (output / "VALIDATION.md").write_text(validation, encoding="utf-8")
    for factor_ref, cases in sorted(cases_by_factor.items()):
        directory = output / factor_ref.replace(".", "_")
        directory.mkdir(parents=True, exist_ok=True)
        cases.to_csv(
            directory / "cases.csv",
            index=False,
            encoding="utf-8-sig",
            float_format="%.8f",
        )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--start", type=date.fromisoformat, default=START_DATE)
    parser.add_argument("--end", type=date.fromisoformat, default=END_DATE)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument(
        "--no-persist-events",
        action="store_true",
        help="skip local high-volume parquet event files",
    )
    args = parser.parse_args(argv)
    run_forward_return_study(
        start=args.start,
        end=args.end,
        output=args.output,
        persist_events=not args.no_persist_events,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
