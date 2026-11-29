"""D25 Strategy One exit-signal census over audited D23 episodes."""

from __future__ import annotations

import argparse
from collections.abc import Collection, Mapping
from datetime import date, timedelta
import hashlib
import json
import math
from pathlib import Path
from typing import Any

import pandas as pd

from core.quant.config import QuantSettings
from core.quant.contracts import OrderSide
from core.quant.data.repository import QuantRepository
from core.quant.engine.constraints import check_tradability
from core.quant.engine.costs import CostModel
from core.quant.research.cash_breadth_reversal_backtest import (
    END_DATE,
    START_DATE,
    _json_safe,
)
from core.quant.research.strategy_one_optimization import SEGMENTS
from core.quant.research.strategy_one_d25_signals import (
    EXIT_SIGNAL_CANDIDATES,
    prepare_exit_signal_frame,
    signal_flags,
)


DECISION_PANEL_COLUMNS = (
    "episode_id",
    "ts_code",
    "entry_date",
    "baseline_exit_date",
    "signal_date",
    "quantity_bought",
    "peak_runup_pct",
    "current_return_pct",
    *EXIT_SIGNAL_CANDIDATES,
    "execution_available",
    "execution_date",
    "execution_delay_sessions",
    "partial_quantity",
    "early_exit_advantage_pct",
)

SIGNAL_EVENT_COLUMNS = (
    "candidate_id",
    *DECISION_PANEL_COLUMNS,
)

_REQUIRED_OUTPUTS = {
    "decision_panel.parquet",
    "signal_events.csv",
    "comparison.csv",
    "stage_decisions.json",
    "cases.csv",
    "audit.json",
    "manifest.json",
    "analysis.md",
}

D23_OFFICIAL_ID = "recent_cohort_any_loss_cap5"
STUDY_VERSION = "strategy-one-optimization.d25.v1"
CASE_COLUMNS = (
    "candidate_id",
    "case_type",
    "episode_id",
    "ts_code",
    "signal_date",
    "execution_date",
    "baseline_exit_date",
    "early_exit_advantage_pct",
)


def _sell_fee_rate(costs: CostModel, raw_open: float, quantity: int) -> float:
    fill_price = costs.fill_price(OrderSide.SELL, raw_open)
    notional = fill_price * quantity
    if notional <= 0:
        return float("nan")
    return costs.costs(OrderSide.SELL, fill_price, quantity).total / notional


def early_exit_label(
    frame: pd.DataFrame,
    *,
    signal_index: int,
    exit_index: int,
    entry_index: int,
    quantity_bought: int,
    costs: CostModel,
) -> dict[str, Any]:
    """Label a one-third next-open sale relative to the D23 baseline exit."""

    if not 0 <= entry_index <= signal_index < exit_index < len(frame):
        raise IndexError("invalid D25 entry/signal/exit positions")
    quantity = (int(quantity_bought / 3) // costs.lot_size) * costs.lot_size
    if quantity <= 0:
        return {
            "execution_available": False,
            "execution_date": None,
            "execution_delay_sessions": None,
            "partial_quantity": 0,
            "early_exit_advantage_pct": float("nan"),
        }

    baseline = frame.iloc[exit_index]
    entry_continuous_open = float(frame.iloc[entry_index]["continuous_open"])
    baseline_continuous_open = float(baseline["continuous_open"])
    baseline_raw_open = float(baseline["open"])
    baseline_fee_rate = _sell_fee_rate(costs, baseline_raw_open, quantity)
    slippage_multiplier = 1.0 - costs.slippage_rate

    for index in range(signal_index + 1, exit_index + 1):
        bar = frame.iloc[index]
        rejection = check_tradability(
            OrderSide.SELL,
            bar,
            persistent=True,
            quantity=quantity,
            lot_size=costs.lot_size,
            price_field="open",
            position_shares=int(quantity_bought),
        )
        if rejection is not None:
            continue
        early_continuous_open = float(bar["continuous_open"])
        early_raw_open = float(bar["open"])
        early_fee_rate = _sell_fee_rate(costs, early_raw_open, quantity)
        gross_advantage = (
            early_continuous_open * slippage_multiplier
            - baseline_continuous_open * slippage_multiplier
        ) / entry_continuous_open
        advantage = (gross_advantage - early_fee_rate + baseline_fee_rate) * 100.0
        return {
            "execution_available": True,
            "execution_date": bar["trade_date"],
            "execution_delay_sessions": index - signal_index,
            "partial_quantity": quantity,
            "early_exit_advantage_pct": advantage,
        }

    return {
        "execution_available": False,
        "execution_date": None,
        "execution_delay_sessions": None,
        "partial_quantity": quantity,
        "early_exit_advantage_pct": float("nan"),
    }


def _as_date(value: Any) -> date:
    parsed = pd.to_datetime(value, errors="coerce")
    if pd.isna(parsed):
        raise ValueError(f"invalid episode date: {value!r}")
    return parsed.date()


def build_decision_panel(
    episodes: pd.DataFrame,
    prepared_bars: pd.DataFrame,
    costs: CostModel,
) -> pd.DataFrame:
    """Expand audited episodes into active, profitable close decisions."""

    required_episodes = {
        "ts_code",
        "entry_date",
        "exit_date",
        "quantity_bought",
    }
    missing = required_episodes.difference(episodes.columns)
    if missing:
        raise ValueError(f"missing D25 episode columns: {sorted(missing)}")
    if episodes.empty:
        return pd.DataFrame(columns=DECISION_PANEL_COLUMNS)
    if episodes.duplicated(["ts_code", "entry_date", "exit_date"]).any():
        raise ValueError("D25 episodes must be unique by code and date range")

    bars_by_code = {
        str(code): frame.sort_values("trade_date", kind="mergesort").reset_index(
            drop=True
        )
        for code, frame in prepared_bars.groupby("ts_code", sort=False)
    }
    rows: list[dict[str, Any]] = []
    for episode_number, episode in enumerate(episodes.itertuples(index=False)):
        code = str(episode.ts_code)
        entry_date = _as_date(episode.entry_date)
        exit_date = _as_date(episode.exit_date)
        if entry_date >= exit_date:
            raise ValueError("D25 episode entry must precede exit")
        frame = bars_by_code.get(code)
        if frame is None:
            raise ValueError(f"missing D25 bars for {code}")
        positions = {
            trade_date: index
            for index, trade_date in enumerate(frame["trade_date"].tolist())
        }
        if entry_date not in positions or exit_date not in positions:
            raise ValueError(f"missing D25 entry/exit bar for {code}")
        entry_index = positions[entry_date]
        exit_index = positions[exit_date]
        if entry_index >= exit_index:
            raise ValueError("D25 episode bar order is invalid")
        order_id = getattr(episode, "entry_order_id", None)
        episode_id = (
            f"{code}:{entry_date.isoformat()}:{exit_date.isoformat()}:"
            f"{order_id or episode_number}"
        )
        entry_open = float(frame.iloc[entry_index]["continuous_open"])
        peak_close = float("-inf")
        for current_index in range(entry_index, exit_index):
            current_close = float(frame.iloc[current_index]["continuous_close"])
            peak_close = max(peak_close, current_close)
            peak_runup_pct = (peak_close / entry_open - 1.0) * 100.0
            current_return_pct = (current_close / entry_open - 1.0) * 100.0
            if peak_runup_pct < 8.0 - 1e-12 or current_return_pct <= 0.0:
                continue
            flags = signal_flags(frame, entry_index, current_index)
            label = early_exit_label(
                frame,
                signal_index=current_index,
                exit_index=exit_index,
                entry_index=entry_index,
                quantity_bought=int(episode.quantity_bought),
                costs=costs,
            )
            rows.append(
                {
                    "episode_id": episode_id,
                    "ts_code": code,
                    "entry_date": entry_date,
                    "baseline_exit_date": exit_date,
                    "signal_date": frame.iloc[current_index]["trade_date"],
                    "quantity_bought": int(episode.quantity_bought),
                    "peak_runup_pct": peak_runup_pct,
                    "current_return_pct": current_return_pct,
                    **flags,
                    **label,
                }
            )
    return pd.DataFrame(rows, columns=DECISION_PANEL_COLUMNS)


def first_signal_events(panel: pd.DataFrame) -> pd.DataFrame:
    """Keep the first trigger for every episode and frozen candidate."""

    if panel.empty:
        return pd.DataFrame(columns=SIGNAL_EVENT_COLUMNS)
    missing = set(EXIT_SIGNAL_CANDIDATES).difference(panel.columns)
    if missing:
        raise ValueError(f"missing D25 signal columns: {sorted(missing)}")
    event_frames: list[pd.DataFrame] = []
    ordered = panel.sort_values(["episode_id", "signal_date"], kind="mergesort")
    for candidate_id in EXIT_SIGNAL_CANDIDATES:
        triggered = ordered.loc[
            ordered[candidate_id].fillna(False).astype(bool)
        ].drop_duplicates("episode_id", keep="first")
        if triggered.empty:
            continue
        event_frames.append(triggered.assign(candidate_id=candidate_id))
    if not event_frames:
        return pd.DataFrame(columns=SIGNAL_EVENT_COLUMNS)
    events = pd.concat(event_frames, ignore_index=True)
    return events.reindex(columns=SIGNAL_EVENT_COLUMNS).sort_values(
        ["candidate_id", "signal_date", "episode_id"],
        kind="mergesort",
    ).reset_index(drop=True)


def summarize_signal_events(events: pd.DataFrame) -> dict[str, Any]:
    """Summarize executable first-signal timing advantages."""

    values = pd.to_numeric(
        events.get("early_exit_advantage_pct", pd.Series(dtype=float)),
        errors="coerce",
    )
    valid = values.dropna()
    delay = pd.to_numeric(
        events.loc[values.notna(), "execution_delay_sessions"]
        if "execution_delay_sessions" in events
        else pd.Series(dtype=float),
        errors="coerce",
    ).dropna()
    count = int(len(valid))
    return {
        "event_count": count,
        "average_advantage_pct": float(valid.mean()) if count else float("nan"),
        "median_advantage_pct": float(valid.median()) if count else float("nan"),
        "positive_advantage_rate": (
            float(valid.gt(0.0).mean()) if count else float("nan")
        ),
        "advantage_q10_pct": (
            float(valid.quantile(0.10)) if count else float("nan")
        ),
        "advantage_q90_pct": (
            float(valid.quantile(0.90)) if count else float("nan")
        ),
        "average_execution_delay_sessions": (
            float(delay.mean()) if len(delay) else float("nan")
        ),
        "unavailable_count": int(len(events) - count),
    }


def build_comparison(events: pd.DataFrame) -> pd.DataFrame:
    """Build full-period and frozen three-segment signal statistics."""

    rows: list[dict[str, Any]] = []
    signal_dates = pd.to_datetime(
        events.get("signal_date", pd.Series(dtype=object)), errors="coerce"
    )
    for candidate_id in EXIT_SIGNAL_CANDIDATES:
        candidate_events = events.loc[
            events.get("candidate_id", pd.Series(dtype=object)).eq(candidate_id)
        ]
        row: dict[str, Any] = {
            "candidate_id": candidate_id,
            **{
                f"full_{key}": value
                for key, value in summarize_signal_events(candidate_events).items()
            },
        }
        candidate_dates = signal_dates.loc[candidate_events.index]
        for segment, (segment_start, segment_end) in SEGMENTS.items():
            mask = candidate_dates.between(
                pd.Timestamp(segment_start), pd.Timestamp(segment_end)
            )
            summary = summarize_signal_events(candidate_events.loc[mask])
            row.update({f"{segment}_{key}": value for key, value in summary.items()})
        rows.append(row)
    return pd.DataFrame(rows)


def build_case_rows(events: pd.DataFrame) -> pd.DataFrame:
    """Return auditable best, median-nearest and worst executable cases."""

    if events.empty:
        return pd.DataFrame(columns=CASE_COLUMNS)
    rows: list[dict[str, Any]] = []
    for candidate_id in EXIT_SIGNAL_CANDIDATES:
        candidate = events.loc[events["candidate_id"].eq(candidate_id)].copy()
        candidate["early_exit_advantage_pct"] = pd.to_numeric(
            candidate["early_exit_advantage_pct"], errors="coerce"
        )
        candidate = candidate.dropna(subset=["early_exit_advantage_pct"])
        if candidate.empty:
            continue
        values = candidate["early_exit_advantage_pct"]
        median = float(values.median())
        indexes = {
            "best": values.idxmax(),
            "typical": (values - median).abs().idxmin(),
            "worst": values.idxmin(),
        }
        for case_type in ("best", "typical", "worst"):
            record = candidate.loc[indexes[case_type]].to_dict()
            rows.append(
                {
                    column: record.get(column)
                    for column in CASE_COLUMNS
                    if column != "case_type"
                }
                | {"case_type": case_type}
            )
    if not rows:
        return pd.DataFrame(columns=CASE_COLUMNS)
    result = pd.DataFrame(rows).reindex(columns=CASE_COLUMNS)
    order = {name: index for index, name in enumerate(EXIT_SIGNAL_CANDIDATES)}
    case_order = {"best": 0, "typical": 1, "worst": 2}
    return (
        result.assign(
            __candidate=result["candidate_id"].map(order),
            __case=result["case_type"].map(case_order),
        )
        .sort_values(["__candidate", "__case"], kind="mergesort")
        .drop(columns=["__candidate", "__case"])
        .reset_index(drop=True)
    )


def _finite(row: Mapping[str, Any], field: str) -> float:
    try:
        value = float(row[field])
    except (KeyError, TypeError, ValueError):
        return float("nan")
    return value if math.isfinite(value) else float("nan")


def _discovery_eligible(row: Mapping[str, Any]) -> bool:
    return bool(
        _finite(row, "discovery_event_count") >= 20
        and _finite(row, "discovery_average_advantage_pct") > 0.0
        and _finite(row, "discovery_median_advantage_pct") >= 0.0
        and _finite(row, "discovery_positive_advantage_rate") >= 0.50
    )


def select_d25_candidate(rows: list[Mapping[str, Any]]) -> dict[str, Any]:
    """Select in discovery and validate the same candidate in confirmation."""

    candidate_ids = [str(row.get("candidate_id")) for row in rows]
    if (
        len(candidate_ids) != len(EXIT_SIGNAL_CANDIDATES)
        or len(set(candidate_ids)) != len(candidate_ids)
        or set(candidate_ids) != set(EXIT_SIGNAL_CANDIDATES)
    ):
        raise ValueError("rows must contain each frozen D25 candidate exactly once")
    eligible = [row for row in rows if _discovery_eligible(row)]
    if not eligible:
        return {
            "discovery_candidate": None,
            "discovery_eligible": [],
            "confirmation": {"evaluated": False, "passed": False, "gates": {}},
            "selected_candidate": None,
            "portfolio_backtest_allowed": False,
        }
    winner = sorted(
        eligible,
        key=lambda row: (
            -_finite(row, "discovery_average_advantage_pct"),
            -_finite(row, "discovery_advantage_q10_pct"),
            -_finite(row, "discovery_median_advantage_pct"),
            -_finite(row, "discovery_event_count"),
            str(row["candidate_id"]),
        ),
    )[0]
    gates = {
        "event_count_ge_10": _finite(winner, "confirmation_event_count") >= 10,
        "average_advantage_gt_zero": (
            _finite(winner, "confirmation_average_advantage_pct") > 0.0
        ),
        "median_advantage_ge_zero": (
            _finite(winner, "confirmation_median_advantage_pct") >= 0.0
        ),
        "positive_advantage_rate_ge_50pct": (
            _finite(winner, "confirmation_positive_advantage_rate") >= 0.50
        ),
    }
    confirmation_passed = bool(all(gates.values()))
    candidate_id = str(winner["candidate_id"])
    return {
        "discovery_candidate": candidate_id,
        "discovery_eligible": sorted(str(row["candidate_id"]) for row in eligible),
        "confirmation": {
            "evaluated": True,
            "passed": confirmation_passed,
            "gates": gates,
        },
        "selected_candidate": candidate_id if confirmation_passed else None,
        "portfolio_backtest_allowed": confirmation_passed,
    }


def build_audit(
    comparison: pd.DataFrame,
    events: pd.DataFrame,
    decision: Mapping[str, Any],
    output_names: Collection[str],
    *,
    input_hashes_valid: bool,
) -> dict[str, Any]:
    """Build the D25 structural and chronology audit."""

    ids = comparison.get("candidate_id", pd.Series(dtype=object)).astype(str)
    exact_candidates = bool(
        len(ids) == len(EXIT_SIGNAL_CANDIDATES)
        and not ids.duplicated().any()
        and set(ids) == set(EXIT_SIGNAL_CANDIDATES)
    )
    unique_events = bool(
        events.empty
        or not events.duplicated(["candidate_id", "episode_id"]).any()
    )
    dated = events.loc[events.get("execution_date", pd.Series(dtype=object)).notna()]
    chronology_valid = bool(
        dated.empty
        or (
            pd.to_datetime(dated["signal_date"])
            < pd.to_datetime(dated["execution_date"])
        ).all()
        and (
            pd.to_datetime(dated["execution_date"])
            <= pd.to_datetime(dated["baseline_exit_date"])
        ).all()
    )
    discovery = decision.get("discovery_candidate")
    selected = decision.get("selected_candidate")
    decision_valid = bool(
        (discovery is None or str(discovery) in EXIT_SIGNAL_CANDIDATES)
        and (selected is None or str(selected) in EXIT_SIGNAL_CANDIDATES)
        and isinstance(decision.get("portfolio_backtest_allowed"), bool)
    )
    outputs_complete = _REQUIRED_OUTPUTS.issubset(set(output_names))
    return {
        "passed": bool(
            exact_candidates
            and unique_events
            and chronology_valid
            and decision_valid
            and input_hashes_valid
            and outputs_complete
        ),
        "exact_candidate_set": exact_candidates,
        "unique_episode_candidate_events": unique_events,
        "chronology_valid": chronology_valid,
        "decision_valid": decision_valid,
        "input_hashes_valid": bool(input_hashes_valid),
        "outputs_complete": outputs_complete,
        "decisions": dict(decision),
    }


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _validate_d24_manifest(d24_manifest: Path) -> tuple[dict[str, Any], Path, str]:
    payload = json.loads(d24_manifest.read_text(encoding="utf-8"))
    audit = payload.get("audit", {})
    decisions = audit.get("decisions", {})
    if (
        payload.get("status") != "complete"
        or not audit.get("passed")
        or decisions.get("official_strategy") != D23_OFFICIAL_ID
    ):
        raise ValueError(
            "D24 manifest must be complete, audited, and preserve the D23 official strategy"
        )
    trades_path = d24_manifest.parent / "candidates" / "d23_baseline" / "trades.csv"
    if not trades_path.is_file():
        raise ValueError("D24 manifest baseline trades are missing")
    trades_hash = _sha256(trades_path)
    declared_hash = payload.get("inputs", {}).get("baseline_trades_sha256")
    if declared_hash is not None and str(declared_hash) != trades_hash:
        raise ValueError("D24 baseline trades hash mismatch")
    return payload, trades_path, trades_hash


def _runtime_hashes() -> dict[str, str]:
    directory = Path(__file__).parent
    return {
        "research/strategy_one_d25.py": _sha256(Path(__file__)),
        "research/strategy_one_d25_signals.py": _sha256(
            directory / "strategy_one_d25_signals.py"
        ),
        "engine/constraints.py": _sha256(directory.parent / "engine" / "constraints.py"),
        "engine/costs.py": _sha256(directory.parent / "engine" / "costs.py"),
        "data/repository.py": _sha256(directory.parent / "data" / "repository.py"),
    }


def _analysis_stub(
    comparison: pd.DataFrame,
    decision: Mapping[str, Any],
    episode_count: int,
) -> str:
    selected = decision.get("selected_candidate") or "无"
    lines = [
        "# D25 退出信号普查",
        "",
        f"- D23 基线闭合持仓：{episode_count} 笔",
        f"- 通过发现段与确认段的候选：{selected}",
        "- 本轮只研究一档三分之一仓位的退出时机，不直接升级正式组合。",
        "",
        "## 候选摘要",
        "",
        "| 候选 | 全期事件 | 全期平均优势 | 发现段平均优势 | 确认段平均优势 | 最终段平均优势 |",
        "|---|---:|---:|---:|---:|---:|",
    ]
    for row in comparison.to_dict(orient="records"):
        def shown(field: str) -> str:
            value = _finite(row, field)
            return "NA" if not math.isfinite(value) else f"{value:.4f}"

        lines.append(
            f"| {row['candidate_id']} | {int(_finite(row, 'full_event_count'))} "
            f"| {shown('full_average_advantage_pct')} "
            f"| {shown('discovery_average_advantage_pct')} "
            f"| {shown('confirmation_average_advantage_pct')} "
            f"| {shown('final_average_advantage_pct')} |"
        )
    lines.extend(
        [
            "",
            "详细案例、阶段门槛与最终研究结论将在机器产物审计后补充。",
            "",
        ]
    )
    return "\n".join(lines)


def _manifest_payload(
    *,
    start: date,
    end: date,
    database: Path,
    database_version: str,
    d24_manifest: Path,
    d24_manifest_sha256: str,
    baseline_trades: Path,
    baseline_trades_sha256: str,
    costs: CostModel,
    decision: Mapping[str, Any],
    audit: Mapping[str, Any],
    output_hashes: Mapping[str, str],
) -> dict[str, Any]:
    return {
        "version": STUDY_VERSION,
        "status": "complete",
        "period": {"start": start.isoformat(), "end": end.isoformat()},
        "inputs": {
            "database": str(database.resolve()),
            "database_version": database_version,
            "d24_manifest": str(d24_manifest.resolve()),
            "d24_manifest_sha256": d24_manifest_sha256,
            "baseline_trades": str(baseline_trades.resolve()),
            "baseline_trades_sha256": baseline_trades_sha256,
            "runtime_code_files": _runtime_hashes(),
        },
        "frozen_parameters": {
            "activation_runup_pct": 8.0,
            "current_return_must_be_positive": True,
            "partial_fraction": 1.0 / 3.0,
            "candidate_order": list(EXIT_SIGNAL_CANDIDATES),
            "segments": {
                name: {"start": bounds[0].isoformat(), "end": bounds[1].isoformat()}
                for name, bounds in SEGMENTS.items()
            },
            "discovery_gates": {
                "event_count": 20,
                "average_advantage_pct_gt": 0.0,
                "median_advantage_pct_ge": 0.0,
                "positive_advantage_rate_ge": 0.50,
            },
            "confirmation_gates": {
                "event_count": 10,
                "average_advantage_pct_gt": 0.0,
                "median_advantage_pct_ge": 0.0,
                "positive_advantage_rate_ge": 0.50,
            },
            "cost_model": costs.to_dict(),
        },
        "decision": dict(decision),
        "output_hashes": dict(output_hashes),
        "audit": dict(audit),
        "evidence_status": (
            "retrospective episode-level exit timing census; final segment is audit-only"
        ),
    }


def run_study(
    *,
    output: Path,
    d24_manifest: Path,
    start: date = START_DATE,
    end: date = END_DATE,
    settings: QuantSettings | None = None,
) -> dict[str, Any]:
    """Run the frozen D25 census over audited D24 baseline episodes."""

    _, trades_path, trades_hash = _validate_d24_manifest(d24_manifest)
    settings = settings or QuantSettings.from_env()
    episodes = pd.read_csv(trades_path)
    episodes["entry_date"] = pd.to_datetime(episodes["entry_date"]).dt.date
    episodes["exit_date"] = pd.to_datetime(episodes["exit_date"]).dt.date
    episodes = episodes.loc[
        episodes["entry_date"].ge(start) & episodes["exit_date"].le(end)
    ].reset_index(drop=True)
    if episodes.empty:
        raise ValueError("D24 baseline trades contain no D25 episodes")
    expected_count = 577 if start == START_DATE and end == END_DATE else None
    if expected_count is not None and len(episodes) != expected_count:
        raise ValueError(
            f"D24 baseline episode count mismatch: {len(episodes)} != {expected_count}"
        )

    output.mkdir(parents=True, exist_ok=True)
    repository = QuantRepository(settings.db_path, read_only=True)
    try:
        prior_dates = repository.load_trade_dates(
            start - timedelta(days=730), start - timedelta(days=1)
        )
        warmup = prior_dates[-100] if len(prior_dates) >= 100 else (
            prior_dates[0] if prior_dates else start
        )
        codes = sorted(episodes["ts_code"].astype(str).unique())
        print(
            json.dumps(
                {
                    "stage": "load_bars",
                    "episode_count": len(episodes),
                    "stock_count": len(codes),
                }
            ),
            flush=True,
        )
        bars = repository.load_standard_bars(warmup, end, codes)
        prepared = prepare_exit_signal_frame(bars)
        costs = CostModel.load_defaults()
        panel = build_decision_panel(episodes, prepared, costs)
        events = first_signal_events(panel)
        comparison = build_comparison(events)
        decision = select_d25_candidate(comparison.to_dict(orient="records"))
        cases = build_case_rows(events)

        panel.to_parquet(output / "decision_panel.parquet", index=False)
        events.to_csv(output / "signal_events.csv", index=False)
        comparison.to_csv(output / "comparison.csv", index=False)
        cases.to_csv(output / "cases.csv", index=False)
        (output / "stage_decisions.json").write_text(
            json.dumps(_json_safe(decision), ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        (output / "analysis.md").write_text(
            _analysis_stub(comparison, decision, len(episodes)), encoding="utf-8"
        )
        audit = build_audit(
            comparison,
            events,
            decision,
            _REQUIRED_OUTPUTS,
            input_hashes_valid=True,
        )
        audit.update(
            {
                "episode_count": int(len(episodes)),
                "decision_panel_rows": int(len(panel)),
                "signal_event_rows": int(len(events)),
                "sequential_design": True,
                "final_segment_audit_only": True,
            }
        )
        (output / "audit.json").write_text(
            json.dumps(_json_safe(audit), ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        hash_names = sorted(_REQUIRED_OUTPUTS - {"manifest.json"})
        output_hashes = {
            name: _sha256(output / name) for name in hash_names if (output / name).is_file()
        }
        manifest = _manifest_payload(
            start=start,
            end=end,
            database=settings.db_path,
            database_version=repository.data_version(),
            d24_manifest=d24_manifest,
            d24_manifest_sha256=_sha256(d24_manifest),
            baseline_trades=trades_path,
            baseline_trades_sha256=trades_hash,
            costs=costs,
            decision=decision,
            audit=audit,
            output_hashes=output_hashes,
        )
        (output / "manifest.json").write_text(
            json.dumps(_json_safe(manifest), ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        return {
            "decision_panel": panel,
            "signal_events": events,
            "comparison": comparison,
            "cases": cases,
            "decisions": decision,
            "audit": audit,
            "manifest": manifest,
        }
    finally:
        repository.close()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--d24-manifest", required=True, type=Path)
    parser.add_argument("--start", type=date.fromisoformat, default=START_DATE)
    parser.add_argument("--end", type=date.fromisoformat, default=END_DATE)
    args = parser.parse_args()
    run_study(
        output=args.output,
        d24_manifest=args.d24_manifest,
        start=args.start,
        end=args.end,
        settings=QuantSettings(db_path=args.db, runs_path=args.output / "runs"),
    )


if __name__ == "__main__":
    main()
