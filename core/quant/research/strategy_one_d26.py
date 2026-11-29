"""D26 Strategy One contextual structural-exit census."""

from __future__ import annotations

import argparse
from collections.abc import Collection, Mapping, Sequence
from datetime import date, timedelta
import hashlib
import json
import math
from pathlib import Path
from typing import Any

import pandas as pd

from core.quant.config import QuantSettings
from core.quant.data.repository import QuantRepository
from core.quant.engine.costs import CostModel
from core.quant.research.cash_breadth_reversal_backtest import (
    END_DATE,
    START_DATE,
    _json_safe,
)
from core.quant.research.strategy_one_d25 import (
    D23_OFFICIAL_ID,
    early_exit_label,
    summarize_signal_events,
)
from core.quant.research.strategy_one_optimization import SEGMENTS


D26_CANDIDATES = (
    "stock_structure_only",
    "stock_plus_market_weak",
    "stock_plus_industry_weak",
    "stock_plus_sync_weak",
)
STUDY_VERSION = "strategy-one-optimization.d26.v1"
MARKET_VERSION = "market.v1"
INDUSTRY_VERSION = "industry.sw_l1.v1"

PANEL_COLUMNS = (
    "episode_id",
    "ts_code",
    "index_code",
    "entry_date",
    "baseline_exit_date",
    "signal_date",
    "quantity_bought",
    "baseline_return_pct",
    "peak_runup_pct",
    "peak_drawdown_pct",
    "current_return_pct",
    "stock_below_ma20",
    "market_weak",
    "industry_weak",
    *D26_CANDIDATES,
    "execution_available",
    "execution_date",
    "execution_delay_sessions",
    "partial_quantity",
    "early_exit_advantage_pct",
)
EVENT_COLUMNS = ("candidate_id", *PANEL_COLUMNS)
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


def prepare_context_frames(
    market_state: pd.DataFrame,
    industry_state: pd.DataFrame,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Normalize context dates and add frozen five-session breadth lags."""

    required_market = {
        "trade_date",
        "market_daily_return_ew",
        "above_ma20_ratio",
    }
    required_industry = {
        "trade_date",
        "index_code",
        "industry_excess_return_5d",
        "industry_above_ma20_ratio",
    }
    missing_market = required_market.difference(market_state.columns)
    missing_industry = required_industry.difference(industry_state.columns)
    if missing_market:
        raise ValueError(f"missing D26 market columns: {sorted(missing_market)}")
    if missing_industry:
        raise ValueError(f"missing D26 industry columns: {sorted(missing_industry)}")

    market = market_state.copy()
    market["trade_date"] = pd.to_datetime(market["trade_date"]).dt.date
    market = market.sort_values("trade_date", kind="mergesort")
    if market["trade_date"].duplicated().any():
        raise ValueError("D26 market state must be unique by date")
    market["__market_above_ma20_lag5"] = pd.to_numeric(
        market["above_ma20_ratio"], errors="coerce"
    ).shift(5)

    industry = industry_state.copy()
    industry["trade_date"] = pd.to_datetime(industry["trade_date"]).dt.date
    industry = industry.sort_values(
        ["index_code", "trade_date"], kind="mergesort"
    )
    if industry.duplicated(["index_code", "trade_date"]).any():
        raise ValueError("D26 industry state must be unique by industry and date")
    industry["__industry_above_ma20_lag5"] = industry.groupby(
        "index_code", sort=False
    )["industry_above_ma20_ratio"].shift(5)
    return market.reset_index(drop=True), industry.reset_index(drop=True)


def _as_date(value: Any) -> date:
    parsed = pd.to_datetime(value, errors="coerce")
    if pd.isna(parsed):
        raise ValueError(f"invalid D26 date: {value!r}")
    return parsed.date()


def _context_weakness(
    market: Mapping[str, Any] | None,
    industry: Mapping[str, Any] | None,
) -> tuple[bool, bool]:
    market_weak = False
    if market is not None:
        daily = pd.to_numeric(market.get("market_daily_return_ew"), errors="coerce")
        breadth = pd.to_numeric(market.get("above_ma20_ratio"), errors="coerce")
        lag = pd.to_numeric(
            market.get("__market_above_ma20_lag5"), errors="coerce"
        )
        market_weak = bool(pd.notna(daily) and pd.notna(breadth) and pd.notna(lag) and daily <= 0 and breadth < lag)

    industry_weak = False
    if industry is not None and str(industry.get("quality_status", "ok")) == "ok":
        excess = pd.to_numeric(
            industry.get("industry_excess_return_5d"), errors="coerce"
        )
        breadth = pd.to_numeric(
            industry.get("industry_above_ma20_ratio"), errors="coerce"
        )
        lag = pd.to_numeric(
            industry.get("__industry_above_ma20_lag5"), errors="coerce"
        )
        industry_weak = bool(pd.notna(excess) and pd.notna(breadth) and pd.notna(lag) and excess < 0 and breadth < lag)
    return market_weak, industry_weak


def build_decision_panel(
    episodes: pd.DataFrame,
    bars: pd.DataFrame,
    market_state: pd.DataFrame,
    industry_state: pd.DataFrame,
    membership: pd.DataFrame,
    costs: CostModel,
) -> pd.DataFrame:
    """Build point-in-time D26 structural-break decisions for D23 episodes."""

    required_episodes = {
        "ts_code",
        "entry_date",
        "exit_date",
        "quantity_bought",
        "return_pct",
    }
    missing = required_episodes.difference(episodes.columns)
    if missing:
        raise ValueError(f"missing D26 episode columns: {sorted(missing)}")
    if episodes.duplicated(["ts_code", "entry_date", "exit_date"]).any():
        raise ValueError("D26 episodes must be unique by code and date range")
    required_membership = {"ts_code", "trade_date", "index_code"}
    missing_membership = required_membership.difference(membership.columns)
    if missing_membership:
        raise ValueError(
            f"missing D26 membership columns: {sorted(missing_membership)}"
        )

    prepared_market, prepared_industry = prepare_context_frames(
        market_state, industry_state
    )
    market_map = {
        row["trade_date"]: row
        for row in prepared_market.to_dict(orient="records")
    }
    industry_map = {
        (str(row["index_code"]), row["trade_date"]): row
        for row in prepared_industry.to_dict(orient="records")
    }
    members = membership.copy()
    members["trade_date"] = pd.to_datetime(members["trade_date"]).dt.date
    if members.duplicated(["ts_code", "trade_date"]).any():
        raise ValueError("D26 membership must be unique by code and date")
    membership_map = {
        (str(row.ts_code), row.trade_date): str(row.index_code)
        for row in members.itertuples(index=False)
        if pd.notna(row.index_code)
    }

    work = bars.copy()
    work["trade_date"] = pd.to_datetime(work["trade_date"]).dt.date
    work = work.sort_values(["ts_code", "trade_date"], kind="mergesort")
    work["__ma20"] = work.groupby("ts_code", sort=False)[
        "continuous_close"
    ].transform(lambda series: pd.to_numeric(series, errors="coerce").rolling(20, min_periods=20).mean())
    bars_by_code = {
        str(code): frame.reset_index(drop=True)
        for code, frame in work.groupby("ts_code", sort=False)
    }

    rows: list[dict[str, Any]] = []
    for episode_number, episode in enumerate(episodes.itertuples(index=False)):
        code = str(episode.ts_code)
        entry_date = _as_date(episode.entry_date)
        exit_date = _as_date(episode.exit_date)
        if entry_date >= exit_date:
            raise ValueError("D26 episode entry must precede exit")
        frame = bars_by_code.get(code)
        if frame is None:
            raise ValueError(f"missing D26 bars for {code}")
        positions = {
            day: index for index, day in enumerate(frame["trade_date"].tolist())
        }
        if entry_date not in positions or exit_date not in positions:
            raise ValueError(f"missing D26 entry/exit bar for {code}")
        entry_index = positions[entry_date]
        exit_index = positions[exit_date]
        order_id = getattr(episode, "entry_order_id", None)
        episode_id = (
            f"{code}:{entry_date.isoformat()}:{exit_date.isoformat()}:"
            f"{order_id or episode_number}"
        )
        entry_open = float(frame.iloc[entry_index]["continuous_open"])
        peak_close = float("-inf")
        for current_index in range(entry_index, exit_index):
            current = frame.iloc[current_index]
            current_close = float(current["continuous_close"])
            peak_close = max(peak_close, current_close)
            peak_runup_pct = (peak_close / entry_open - 1.0) * 100.0
            peak_drawdown_pct = (1.0 - current_close / peak_close) * 100.0
            current_return_pct = (current_close / entry_open - 1.0) * 100.0
            ma20 = pd.to_numeric(current["__ma20"], errors="coerce")
            stock_below_ma20 = bool(pd.notna(ma20) and current_close < ma20)
            structure = bool(
                peak_runup_pct >= 15.0 - 1e-12
                and peak_drawdown_pct >= 8.0 - 1e-12
                and current_return_pct > 0.0
                and stock_below_ma20
            )
            if not structure:
                continue
            signal_date = current["trade_date"]
            index_code = membership_map.get((code, signal_date))
            market_record = market_map.get(signal_date)
            industry_record = (
                industry_map.get((index_code, signal_date))
                if index_code is not None
                else None
            )
            market_weak, industry_weak = _context_weakness(
                market_record, industry_record
            )
            flags = {
                "stock_structure_only": True,
                "stock_plus_market_weak": market_weak,
                "stock_plus_industry_weak": industry_weak,
                "stock_plus_sync_weak": market_weak and industry_weak,
            }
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
                    "index_code": index_code,
                    "entry_date": entry_date,
                    "baseline_exit_date": exit_date,
                    "signal_date": signal_date,
                    "quantity_bought": int(episode.quantity_bought),
                    "baseline_return_pct": float(episode.return_pct),
                    "peak_runup_pct": peak_runup_pct,
                    "peak_drawdown_pct": peak_drawdown_pct,
                    "current_return_pct": current_return_pct,
                    "stock_below_ma20": stock_below_ma20,
                    "market_weak": market_weak,
                    "industry_weak": industry_weak,
                    **flags,
                    **label,
                }
            )
    return pd.DataFrame(rows, columns=PANEL_COLUMNS)


def first_signal_events(panel: pd.DataFrame) -> pd.DataFrame:
    if panel.empty:
        return pd.DataFrame(columns=EVENT_COLUMNS)
    event_frames: list[pd.DataFrame] = []
    ordered = panel.sort_values(["episode_id", "signal_date"], kind="mergesort")
    for candidate_id in D26_CANDIDATES:
        triggered = ordered.loc[
            ordered[candidate_id].fillna(False).astype(bool)
        ].drop_duplicates("episode_id", keep="first")
        if not triggered.empty:
            event_frames.append(triggered.assign(candidate_id=candidate_id))
    if not event_frames:
        return pd.DataFrame(columns=EVENT_COLUMNS)
    return (
        pd.concat(event_frames, ignore_index=True)
        .reindex(columns=EVENT_COLUMNS)
        .sort_values(["candidate_id", "signal_date", "episode_id"], kind="mergesort")
        .reset_index(drop=True)
    )


def summarize_context_events(events: pd.DataFrame) -> dict[str, Any]:
    summary = summarize_signal_events(events)
    advantages = pd.to_numeric(
        events.get("early_exit_advantage_pct", pd.Series(dtype=float)),
        errors="coerce",
    )
    baseline = pd.to_numeric(
        events.get("baseline_return_pct", pd.Series(dtype=float)), errors="coerce"
    )
    right_tail = advantages.notna() & baseline.ge(50.0)
    summary["right_tail_event_count"] = int(right_tail.sum())
    summary["right_tail_harm_count"] = int(
        (right_tail & advantages.le(-20.0)).sum()
    )
    return summary


def build_comparison(events: pd.DataFrame) -> pd.DataFrame:
    signal_dates = pd.to_datetime(
        events.get("signal_date", pd.Series(dtype=object)), errors="coerce"
    )
    rows: list[dict[str, Any]] = []
    for candidate_id in D26_CANDIDATES:
        candidate = events.loc[
            events.get("candidate_id", pd.Series(dtype=object)).eq(candidate_id)
        ]
        row: dict[str, Any] = {
            "candidate_id": candidate_id,
            **{
                f"full_{key}": value
                for key, value in summarize_context_events(candidate).items()
            },
        }
        dates = signal_dates.loc[candidate.index]
        for segment, (segment_start, segment_end) in SEGMENTS.items():
            mask = dates.between(pd.Timestamp(segment_start), pd.Timestamp(segment_end))
            row.update(
                {
                    f"{segment}_{key}": value
                    for key, value in summarize_context_events(candidate.loc[mask]).items()
                }
            )
        rows.append(row)
    return pd.DataFrame(rows)


def build_case_rows(events: pd.DataFrame) -> pd.DataFrame:
    """Return best, median-nearest and worst cases for every D26 candidate."""

    if events.empty:
        return pd.DataFrame(columns=CASE_COLUMNS)
    rows: list[dict[str, Any]] = []
    for candidate_id in D26_CANDIDATES:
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
    return pd.DataFrame(rows).reindex(columns=CASE_COLUMNS).reset_index(drop=True)


def _finite(row: Mapping[str, Any], field: str) -> float:
    try:
        value = float(row[field])
    except (KeyError, TypeError, ValueError):
        return float("nan")
    return value if math.isfinite(value) else float("nan")


def _eligible(row: Mapping[str, Any], segment: str, minimum_count: int) -> bool:
    return bool(
        _finite(row, f"{segment}_event_count") >= minimum_count
        and _finite(row, f"{segment}_average_advantage_pct") > 0.0
        and _finite(row, f"{segment}_median_advantage_pct") >= 0.0
        and _finite(row, f"{segment}_positive_advantage_rate") >= 0.50
        and _finite(row, f"{segment}_advantage_q10_pct") >= -10.0
        and _finite(row, f"{segment}_right_tail_harm_count") == 0.0
    )


def select_d26_candidate(rows: list[Mapping[str, Any]]) -> dict[str, Any]:
    ids = [str(row.get("candidate_id")) for row in rows]
    if len(ids) != len(D26_CANDIDATES) or len(set(ids)) != len(ids) or set(ids) != set(D26_CANDIDATES):
        raise ValueError("rows must contain each frozen D26 candidate exactly once")
    discovery = [row for row in rows if _eligible(row, "discovery", 15)]
    if not discovery:
        return {
            "discovery_candidate": None,
            "discovery_eligible": [],
            "confirmation": {"evaluated": False, "passed": False, "gates": {}},
            "selected_candidate": None,
            "portfolio_backtest_allowed": False,
        }
    winner = sorted(
        discovery,
        key=lambda row: (
            -_finite(row, "discovery_average_advantage_pct"),
            -_finite(row, "discovery_advantage_q10_pct"),
            -_finite(row, "discovery_median_advantage_pct"),
            -_finite(row, "discovery_event_count"),
            str(row["candidate_id"]),
        ),
    )[0]
    gates = {
        "event_count_ge_8": _finite(winner, "confirmation_event_count") >= 8,
        "average_advantage_gt_zero": _finite(winner, "confirmation_average_advantage_pct") > 0,
        "median_advantage_ge_zero": _finite(winner, "confirmation_median_advantage_pct") >= 0,
        "positive_rate_ge_50pct": _finite(winner, "confirmation_positive_advantage_rate") >= 0.50,
        "q10_ge_minus_10pct": _finite(winner, "confirmation_advantage_q10_pct") >= -10.0,
        "right_tail_harm_zero": _finite(winner, "confirmation_right_tail_harm_count") == 0,
    }
    passed = bool(all(gates.values()))
    candidate_id = str(winner["candidate_id"])
    return {
        "discovery_candidate": candidate_id,
        "discovery_eligible": sorted(str(row["candidate_id"]) for row in discovery),
        "confirmation": {"evaluated": True, "passed": passed, "gates": gates},
        "selected_candidate": candidate_id if passed else None,
        "portfolio_backtest_allowed": passed,
    }


def build_audit(
    comparison: pd.DataFrame,
    events: pd.DataFrame,
    decision: Mapping[str, Any],
    output_names: Collection[str],
) -> dict[str, Any]:
    ids = comparison.get("candidate_id", pd.Series(dtype=object)).astype(str)
    exact = bool(len(ids) == len(D26_CANDIDATES) and not ids.duplicated().any() and set(ids) == set(D26_CANDIDATES))
    unique = bool(events.empty or not events.duplicated(["candidate_id", "episode_id"]).any())
    dated = events.loc[events["execution_date"].notna()] if "execution_date" in events else events.iloc[0:0]
    chronology = bool(
        dated.empty
        or (
            (pd.to_datetime(dated["signal_date"]) < pd.to_datetime(dated["execution_date"])).all()
            and (pd.to_datetime(dated["execution_date"]) <= pd.to_datetime(dated["baseline_exit_date"])).all()
        )
    )
    selected = decision.get("selected_candidate")
    decision_valid = selected is None or str(selected) in D26_CANDIDATES
    outputs_complete = _REQUIRED_OUTPUTS.issubset(set(output_names))
    return {
        "passed": bool(exact and unique and chronology and decision_valid and outputs_complete),
        "exact_candidate_set": exact,
        "unique_episode_candidate_events": unique,
        "chronology_valid": chronology,
        "decision_valid": bool(decision_valid),
        "outputs_complete": outputs_complete,
        "decisions": dict(decision),
    }


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _frame_sha256(frame: pd.DataFrame, columns: Sequence[str]) -> str:
    selected = frame.loc[:, list(columns)].copy()
    values = pd.util.hash_pandas_object(selected, index=False).values.tobytes()
    return hashlib.sha256(values).hexdigest()


def _validate_d24_manifest(d24_manifest: Path) -> tuple[Path, str]:
    payload = json.loads(d24_manifest.read_text(encoding="utf-8"))
    audit = payload.get("audit", {})
    if (
        payload.get("status") != "complete"
        or not audit.get("passed")
        or audit.get("decisions", {}).get("official_strategy") != D23_OFFICIAL_ID
    ):
        raise ValueError("D24 manifest must be complete, audited, and preserve D23")
    trades = d24_manifest.parent / "candidates" / "d23_baseline" / "trades.csv"
    if not trades.is_file():
        raise ValueError("D24 baseline trades are missing")
    return trades, _sha256(trades)


def _load_membership(
    repository: QuantRepository,
    start: date,
    end: date,
    codes: Sequence[str],
) -> pd.DataFrame:
    placeholders = ", ".join("?" for _ in codes)
    rows = repository.connection.execute(
        "SELECT c.cal_date AS trade_date, m.ts_code, m.index_code "
        "FROM trade_calendar c JOIN raw_industry_member m "
        "ON m.in_date <= c.cal_date AND (m.out_date IS NULL OR c.cal_date < m.out_date) "
        "WHERE c.exchange = 'SSE' AND c.is_open = 1 "
        "AND c.cal_date >= ? AND c.cal_date <= ? "
        f"AND m.ts_code IN ({placeholders}) "
        "ORDER BY c.cal_date, m.ts_code",
        [start, end, *codes],
    ).df()
    if rows.empty:
        return pd.DataFrame(columns=["trade_date", "ts_code", "index_code"])
    rows["trade_date"] = pd.to_datetime(rows["trade_date"]).dt.date
    return rows


def _analysis_stub(comparison: pd.DataFrame, decision: Mapping[str, Any]) -> str:
    lines = [
        "# D26 市场/行业条件化退出",
        "",
        f"发现候选：{decision.get('discovery_candidate') or '无'}",
        f"确认通过：{decision.get('selected_candidate') or '无'}",
        "",
        "| 候选 | 全期事件 | 平均优势 | 中位优势 | 正优势率 | 右尾伤害 |",
        "|---|---:|---:|---:|---:|---:|",
    ]
    for row in comparison.to_dict(orient="records"):
        lines.append(
            f"| {row['candidate_id']} | {int(_finite(row, 'full_event_count'))} "
            f"| {_finite(row, 'full_average_advantage_pct'):.4f} "
            f"| {_finite(row, 'full_median_advantage_pct'):.4f} "
            f"| {_finite(row, 'full_positive_advantage_rate'):.4f} "
            f"| {int(_finite(row, 'full_right_tail_harm_count'))} |"
        )
    return "\n".join(lines) + "\n"


def run_study(
    *,
    output: Path,
    d24_manifest: Path,
    start: date = START_DATE,
    end: date = END_DATE,
    settings: QuantSettings | None = None,
) -> dict[str, Any]:
    trades_path, trades_hash = _validate_d24_manifest(d24_manifest)
    settings = settings or QuantSettings.from_env()
    episodes = pd.read_csv(trades_path)
    episodes["entry_date"] = pd.to_datetime(episodes["entry_date"]).dt.date
    episodes["exit_date"] = pd.to_datetime(episodes["exit_date"]).dt.date
    episodes = episodes.loc[episodes.entry_date.ge(start) & episodes.exit_date.le(end)].reset_index(drop=True)
    if start == START_DATE and end == END_DATE and len(episodes) != 577:
        raise ValueError(f"D24 baseline episode count mismatch: {len(episodes)} != 577")

    output.mkdir(parents=True, exist_ok=True)
    repository = QuantRepository(settings.db_path, read_only=True)
    try:
        prior_dates = repository.load_trade_dates(start - timedelta(days=730), start - timedelta(days=1))
        warmup = prior_dates[-100] if len(prior_dates) >= 100 else (prior_dates[0] if prior_dates else start)
        codes = sorted(episodes.ts_code.astype(str).unique())
        print(json.dumps({"stage": "load_context", "episodes": len(episodes), "stocks": len(codes)}), flush=True)
        bars = repository.load_standard_bars(warmup, end, codes)
        market = repository.load_market_states(warmup, end, MARKET_VERSION)
        industry = repository.load_industry_states(warmup, end, INDUSTRY_VERSION)
        membership = _load_membership(repository, start, end, codes)
        costs = CostModel.load_defaults()
        panel = build_decision_panel(episodes, bars, market, industry, membership, costs)
        events = first_signal_events(panel)
        comparison = build_comparison(events)
        decision = select_d26_candidate(comparison.to_dict(orient="records"))
        cases = build_case_rows(events)

        panel.to_parquet(output / "decision_panel.parquet", index=False)
        events.to_csv(output / "signal_events.csv", index=False)
        comparison.to_csv(output / "comparison.csv", index=False)
        cases.to_csv(output / "cases.csv", index=False)
        (output / "stage_decisions.json").write_text(json.dumps(_json_safe(decision), ensure_ascii=False, indent=2), encoding="utf-8")
        (output / "analysis.md").write_text(_analysis_stub(comparison, decision), encoding="utf-8")
        audit = build_audit(comparison, events, decision, _REQUIRED_OUTPUTS)
        audit.update(
            {
                "episode_count": int(len(episodes)),
                "decision_panel_rows": int(len(panel)),
                "signal_event_rows": int(len(events)),
                "membership_missing_rows": int(panel["index_code"].isna().sum()) if not panel.empty else 0,
                "sequential_design": True,
                "final_segment_audit_only": True,
            }
        )
        (output / "audit.json").write_text(json.dumps(_json_safe(audit), ensure_ascii=False, indent=2), encoding="utf-8")
        output_hashes = {
            name: _sha256(output / name)
            for name in sorted(_REQUIRED_OUTPUTS - {"manifest.json"})
        }
        runtime = {
            "research/strategy_one_d26.py": _sha256(Path(__file__)),
            "research/strategy_one_d25.py": _sha256(Path(__file__).with_name("strategy_one_d25.py")),
            "engine/constraints.py": _sha256(Path(__file__).parents[1] / "engine" / "constraints.py"),
            "engine/costs.py": _sha256(Path(__file__).parents[1] / "engine" / "costs.py"),
            "data/repository.py": _sha256(Path(__file__).parents[1] / "data" / "repository.py"),
        }
        manifest = {
            "version": STUDY_VERSION,
            "status": "complete",
            "period": {"start": start.isoformat(), "end": end.isoformat()},
            "inputs": {
                "database": str(settings.db_path.resolve()),
                "database_version": repository.data_version(),
                "d24_manifest": str(d24_manifest.resolve()),
                "d24_manifest_sha256": _sha256(d24_manifest),
                "baseline_trades": str(trades_path.resolve()),
                "baseline_trades_sha256": trades_hash,
                "market_version": MARKET_VERSION,
                "market_state_sha256": _frame_sha256(market, ["trade_date", "above_ma20_ratio", "market_daily_return_ew"]),
                "industry_version": INDUSTRY_VERSION,
                "industry_state_sha256": _frame_sha256(industry, ["trade_date", "index_code", "industry_above_ma20_ratio", "industry_excess_return_5d"]),
                "runtime_code_files": runtime,
            },
            "frozen_parameters": {
                "activation_runup_pct": 15.0,
                "peak_drawdown_pct": 8.0,
                "stock_below_ma20": True,
                "context_lag_sessions": 5,
                "partial_fraction": 1.0 / 3.0,
                "candidate_order": list(D26_CANDIDATES),
                "cost_model": costs.to_dict(),
            },
            "decision": decision,
            "output_hashes": output_hashes,
            "audit": audit,
            "evidence_status": "retrospective segmented contextual exit census; final segment is audit-only",
        }
        (output / "manifest.json").write_text(json.dumps(_json_safe(manifest), ensure_ascii=False, indent=2), encoding="utf-8")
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
