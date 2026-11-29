"""Ordered robustness study for Strategy One.

The study extends the frozen D17 candidate in three sequential dimensions:
selection quality, next-open execution, and exit behavior.  Helpers in this
module are deliberately pure so thresholds and promotion rules can be tested
without running the full portfolio engine.
"""
from __future__ import annotations

import argparse
from collections import Counter
from collections.abc import Callable, Sequence
from datetime import date
import hashlib
import json
import math
from pathlib import Path
from typing import Any

import pandas as pd

from core.quant.analytics.metrics import compute_metrics
from core.quant.config import QuantSettings
from core.quant.contracts import OrderRequest, OrderSide
from core.quant.data.repository import QuantRepository
from core.quant.engine.backtest import BacktestEngine
from core.quant.engine.costs import CostModel
from core.quant.engine.corporate_actions import CorporateActionBook
from core.quant.research.cash_breadth_reversal_backtest import (
    END_DATE,
    FACTOR_REF,
    HIT_COLUMN,
    SCORE_COLUMN,
    START_DATE,
    _json_safe,
    _runtime_code_hashes,
    _strategy,
    apply_candidate_gate,
)
from core.quant.research.matrix import (
    ENGINE_BAR_COLUMNS,
    _benchmark,
    closed_episode_rows,
    count_entry_signals,
    event_metrics,
)
from core.quant.research.reversal_matrix import add_signal_dates, yearly_event_rows
from core.quant.service import (
    _ExitRules,
    _SignalExecutor,
    _factor_warmup_start,
    _reset_order_counter,
)
from core.quant.strategy.evaluator import build_signal_frame


SELECTION_VARIANTS = (
    "baseline_rank",
    "moderate_volume",
    "candle_quality",
    "fresh_combined",
)
ENTRY_VARIANTS = ("next_open", "next_open_gap_guard")
STUDY_VERSION = "strategy-one-optimization.d18.v1"
SEGMENTS = {
    "discovery": (date(2016, 1, 4), date(2020, 12, 31)),
    "confirmation": (date(2021, 1, 1), date(2024, 12, 31)),
    "final": (date(2025, 1, 1), date(2026, 12, 31)),
}

_DISABLED_TREND_PARAMS = {
    "ma20_break_days": 10_000,
    "trailing_activate_pct": 1_000.0,
    "trailing_drawdown_pct": 1.0,
}
EXIT_VARIANTS: dict[str, dict[str, float | int]] = {
    "hold15_stop7": {
        **_DISABLED_TREND_PARAMS,
        "stop_loss_pct": 0.07,
        "max_holding_days": 15,
    },
    "hold20_stop5": {
        **_DISABLED_TREND_PARAMS,
        "stop_loss_pct": 0.05,
        "max_holding_days": 20,
    },
    "hold20_stop7": {
        **_DISABLED_TREND_PARAMS,
        "stop_loss_pct": 0.07,
        "max_holding_days": 20,
    },
    "hold20_stop10": {
        **_DISABLED_TREND_PARAMS,
        "stop_loss_pct": 0.10,
        "max_holding_days": 20,
    },
    "hold30_stop7": {
        **_DISABLED_TREND_PARAMS,
        "stop_loss_pct": 0.07,
        "max_holding_days": 30,
    },
    "hold20_stop7_trail10_5": {
        "ma20_break_days": 10_000,
        "stop_loss_pct": 0.07,
        "trailing_activate_pct": 0.10,
        "trailing_drawdown_pct": 0.05,
        "max_holding_days": 20,
    },
}


def _finite_number(row: dict[str, Any], field: str) -> float:
    try:
        value = float(row[field])
    except (KeyError, TypeError, ValueError):
        return float("nan")
    return value if math.isfinite(value) else float("nan")


def select_stage_winner(
    rows: Sequence[dict[str, Any]],
    *,
    baseline_id: str,
) -> dict[str, Any]:
    """Choose one robust stage winner using only discovery/confirmation data.

    A candidate must have a positive average event return in both segments.
    Eligible candidates are ordered by confirmation profit factor, then
    confirmation average return, and finally candidate id.  The final-audit
    segment is deliberately excluded from this choice.
    """
    by_id = {str(row["candidate_id"]): row for row in rows}
    if baseline_id not in by_id:
        raise ValueError(f"missing baseline candidate: {baseline_id}")
    eligible: list[dict[str, Any]] = []
    rejections: dict[str, list[str]] = {}
    for candidate_id in sorted(by_id):
        row = by_id[candidate_id]
        reasons: list[str] = []
        discovery = _finite_number(row, "discovery_average_event_return")
        confirmation = _finite_number(row, "confirmation_average_event_return")
        profit_factor = _finite_number(row, "confirmation_event_profit_factor")
        if not math.isfinite(discovery) or discovery <= 0.0:
            reasons.append("discovery_not_positive")
        if not math.isfinite(confirmation) or confirmation <= 0.0:
            reasons.append("confirmation_not_positive")
        if not math.isfinite(profit_factor) or profit_factor <= 0.0:
            reasons.append("confirmation_profit_factor_missing")
        if reasons:
            if candidate_id != baseline_id:
                rejections[candidate_id] = reasons
        else:
            eligible.append(row)
    if not eligible:
        winner_id = baseline_id
    else:
        eligible.sort(
            key=lambda row: (
                -_finite_number(row, "confirmation_event_profit_factor"),
                -_finite_number(row, "confirmation_average_event_return"),
                str(row["candidate_id"]),
            )
        )
        winner_id = str(eligible[0]["candidate_id"])
    return {
        "baseline_id": baseline_id,
        "winner_id": winner_id,
        "eligible_ids": sorted(str(row["candidate_id"]) for row in eligible),
        "rejections": rejections,
        "selection_fields": [
            "confirmation_event_profit_factor",
            "confirmation_average_event_return",
            "candidate_id",
        ],
    }


def evaluate_upgrade_gates(
    candidate: dict[str, Any],
    d17_baseline: dict[str, Any],
) -> dict[str, Any]:
    """Apply the preregistered absolute and D17-relative promotion gates."""
    annualized = _finite_number(candidate, "annualized_return")
    drawdown = _finite_number(candidate, "max_drawdown")
    profit_factor = _finite_number(candidate, "profit_factor")
    oos_average = _finite_number(candidate, "oos_average_event_return")
    oos_pf = _finite_number(candidate, "oos_event_profit_factor")
    oos_count = _finite_number(candidate, "oos_closed_event_count")
    positive_years = _finite_number(candidate, "positive_years_2021_2026")
    final_average = _finite_number(candidate, "final_average_event_return")
    sharpe = _finite_number(candidate, "sharpe")
    baseline_return = _finite_number(d17_baseline, "annualized_return")
    baseline_drawdown = _finite_number(d17_baseline, "max_drawdown")
    baseline_pf = _finite_number(d17_baseline, "profit_factor")
    baseline_sharpe = _finite_number(d17_baseline, "sharpe")
    improvement = (
        sharpe >= baseline_sharpe + 0.05
        or drawdown <= baseline_drawdown - 0.02
        or profit_factor >= baseline_pf + 0.10
    )
    gates = {
        "annualized_return_ge_5pct": annualized >= 0.05,
        "max_drawdown_le_25pct": drawdown <= 0.25,
        "portfolio_profit_factor_ge_1_20": profit_factor >= 1.20,
        "oos_event_average_gt_0_5pct": oos_average > 0.5,
        "oos_event_profit_factor_ge_1_10": oos_pf >= 1.10,
        "oos_positive_years_5_of_6": positive_years >= 5,
        "minimum_oos_trades_100": oos_count >= 100,
        "final_audit_average_event_return_gt_zero": final_average > 0.0,
        "improves_d17_risk_or_efficiency": bool(improvement),
        "annualized_return_at_least_80pct_of_d17": (
            annualized >= baseline_return * 0.80
        ),
    }
    return {"passed": bool(all(gates.values())), "gates": gates}


class _StrategyOneExitRules(_ExitRules):
    """D18 exit rules that reset trailing state on every new position."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._peak_entry_dates: dict[str, date | None] = {}

    def _trend_risk(
        self,
        ts_code: str,
        trade_date: date,
        position: Any,
        bar: pd.Series,
    ) -> str | None:
        entry_date = position.last_buy_date
        if self._peak_entry_dates.get(ts_code) != entry_date:
            self._peak.pop(ts_code, None)
            self._peak_entry_dates[ts_code] = entry_date
        return super()._trend_risk(ts_code, trade_date, position, bar)


def _segment_metrics(
    trades: list[dict[str, Any]],
    segment_start: date,
    segment_end: date,
) -> dict[str, float]:
    selected = [
        trade
        for trade in trades
        if trade.get("signal_date")
        and segment_start
        <= date.fromisoformat(str(trade["signal_date"]))
        <= segment_end
    ]
    metrics = event_metrics(
        selected,
        signal_count=len(selected),
        buy_event_count=len(selected),
    )
    return {
        key: value
        for key, value in metrics.items()
        if key not in {"signal_count", "buy_event_count"}
    }


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _candidate_id(selection: str, entry: str, exit_variant: str) -> str:
    return f"{selection}__{entry}__{exit_variant}"


def _prepare_quality_candidates(
    candidates: pd.DataFrame,
    signal_frame: pd.DataFrame,
    factor_bars: pd.DataFrame,
) -> pd.DataFrame:
    """Enrich only D17-eligible rows instead of materializing an 11m-row join."""
    eligible = candidates.loc[
        candidates.raw_hit.fillna(False)
        & candidates.cash_hit.fillna(False)
        & candidates.breadth_rebound_hit.fillna(False)
    ].copy()
    feature_names = {
        "days_since_cross": f"{FACTOR_REF}.days_since_cross",
        "volume_ratio_ma5": f"{FACTOR_REF}.volume_ratio_ma5",
        "daily_return_pct": f"{FACTOR_REF}.daily_return_pct",
        "distance_to_ma5_pct": f"{FACTOR_REF}.distance_to_ma5_pct",
    }
    missing = set(feature_names.values()).difference(signal_frame.columns)
    if missing:
        raise ValueError(f"missing factor features: {sorted(missing)}")
    raw_mask = signal_frame[HIT_COLUMN].fillna(False).astype(bool).to_numpy()
    signal_columns = ["ts_code", "trade_date", *feature_names.values()]
    raw_features = signal_frame.loc[raw_mask, signal_columns].copy()
    bar_columns = [
        "ts_code", "trade_date", "continuous_open", "continuous_high",
        "continuous_low", "continuous_close",
    ]
    raw_features = raw_features.rename(columns={value: key for key, value in feature_names.items()})
    enriched = eligible.merge(
        raw_features,
        on=["ts_code", "trade_date"],
        how="left",
        validate="one_to_one",
    )
    eligible_keys = set(zip(enriched.ts_code, enriched.trade_date))
    bar_positions = [
        position
        for position, key in enumerate(zip(factor_bars.ts_code, factor_bars.trade_date))
        if key in eligible_keys
    ]
    selected_bars = factor_bars.iloc[bar_positions][bar_columns].copy()
    enriched = enriched.merge(
        selected_bars,
        on=["ts_code", "trade_date"],
        how="left",
        validate="one_to_one",
    )
    return add_candle_quality_features(enriched)


def _write_candidate_outputs(
    directory: Path,
    result: Any,
    trades: list[dict[str, Any]],
    spec: Any,
    exit_params: dict[str, float | int],
    gap_rejections: list[dict[str, object]],
) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    result.equity_curve.reset_index().to_csv(directory / "equity.csv", index=False)
    pd.DataFrame(trades).to_csv(directory / "trades.csv", index=False)
    pd.DataFrame(gap_rejections).to_csv(directory / "entry_rejections.csv", index=False)
    payload = spec.model_dump(mode="json", by_alias=True, exclude_none=True)
    payload["resolved_exit_params"] = exit_params
    (directory / "strategy.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


def run_study(
    *,
    output: Path,
    d6_manifest: Path,
    d13_manifest: Path,
    d17_manifest: Path,
    start: date = START_DATE,
    end: date = END_DATE,
    settings: QuantSettings | None = None,
) -> dict[str, object]:
    """Run D18 in the frozen selection -> entry -> exit sequence."""
    settings = settings or QuantSettings.from_env()
    manifests = {
        "d6": json.loads(d6_manifest.read_text(encoding="utf-8")),
        "d13": json.loads(d13_manifest.read_text(encoding="utf-8")),
        "d17": json.loads(d17_manifest.read_text(encoding="utf-8")),
    }
    if manifests["d6"].get("status") != "complete" or not manifests["d6"].get("audit", {}).get("passed"):
        raise ValueError("D6 manifest must be complete and audited")
    if manifests["d13"].get("status") != "complete" or not manifests["d13"].get("audit", {}).get("passed"):
        raise ValueError("D13 manifest must be complete and audited")
    if (
        manifests["d17"].get("status") != "complete"
        or not manifests["d17"].get("audit", {}).get("passed")
        or not manifests["d17"].get("audit", {}).get("strategy_gate_passed")
    ):
        raise ValueError("D17 manifest must be complete, audited, and promoted")
    candidate_cache = Path(manifests["d17"]["inputs"]["candidate_cache"])
    if _sha256(candidate_cache) != manifests["d17"]["inputs"]["candidate_cache_sha256"]:
        raise ValueError("D17 candidate cache hash mismatch")
    d17_comparison = pd.read_csv(d17_manifest.parent / "comparison.csv")
    d17_baseline = d17_comparison.loc[
        d17_comparison.variant.eq("cash_value_breadth_rebound_technical")
    ].iloc[0].to_dict()

    output.mkdir(parents=True, exist_ok=True)
    repository = QuantRepository(settings.db_path, read_only=True)
    try:
        master, _ = _strategy("strategy_one_d18_master", "fixed20_stop7")
        warmup = _factor_warmup_start(repository, master, start)
        factor_bars = repository.load_standard_bars(warmup, end)
        bars = factor_bars.loc[
            factor_bars.trade_date.ge(start), ENGINE_BAR_COLUMNS
        ].copy()
        signal_frame = build_signal_frame(
            master,
            factor_bars,
            cache_dir=settings.db_path.parent / "factor_cache",
        )
        candidates = pd.read_parquet(candidate_cache)
        candidates["trade_date"] = pd.to_datetime(candidates.trade_date).dt.date
        quality_candidates = _prepare_quality_candidates(
            candidates, signal_frame, factor_bars
        )
        base_frame = signal_frame[["ts_code", "trade_date", HIT_COLUMN, SCORE_COLUMN]].copy()
        cost_model = CostModel.load_defaults()
        corporate_actions = repository.load_corporate_actions(start, end)
        benchmark = _benchmark(repository, start, end)
        trade_dates = sorted(bars.trade_date.unique())
        run_cache: dict[tuple[str, str, str], dict[str, Any]] = {}
        comparison_rows: list[dict[str, Any]] = []
        yearly_rows: list[dict[str, Any]] = []
        exit_rows: list[dict[str, Any]] = []

        def run_candidate(selection: str, entry: str, exit_variant: str) -> dict[str, Any]:
            key = (selection, entry, exit_variant)
            if key in run_cache:
                return run_cache[key]
            candidate_id = _candidate_id(*key)
            print(json.dumps({"stage": "candidate", "candidate_id": candidate_id}, ensure_ascii=False), flush=True)
            spec, _ = _strategy(candidate_id, "fixed20_stop7")
            exit_params = exit_variant_params(exit_variant)
            gated = apply_selection_variant(quality_candidates, selection)
            hits = gated.loc[gated.entry_hit, ["ts_code", "trade_date", "rank_score"]].copy()
            hits["entry_hit"] = True
            frame = base_frame.merge(
                hits,
                on=["ts_code", "trade_date"],
                how="left",
                validate="one_to_one",
            )
            frame[HIT_COLUMN] = frame.entry_hit.fillna(False).astype("boolean")
            frame[SCORE_COLUMN] = pd.to_numeric(frame.rank_score, errors="coerce")
            frame = frame.drop(columns=["entry_hit", "rank_score"])
            _reset_order_counter()
            signal_count = count_entry_signals(spec, frame, start)
            exit_rules = _StrategyOneExitRules(
                spec, frame, bars, params=exit_params
            )
            raw_executor = _SignalExecutor(spec, frame, exit_rules, cost_model)
            gap_guard: NextOpenGapGuard | None = None
            executor: Callable[[date, Any, Any], list[OrderRequest]] = raw_executor
            if entry == "next_open_gap_guard":
                gap_guard = NextOpenGapGuard(raw_executor, trade_dates)
                executor = gap_guard
            engine = BacktestEngine(
                bars,
                1_000_000.0,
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
            trades = add_signal_dates(
                closed_episode_rows(result.fills, result.corporate_actions),
                result.orders,
                result.fills,
            )
            metrics.update(event_metrics(
                trades,
                signal_count=signal_count,
                buy_event_count=sum(fill.side == OrderSide.BUY for fill in result.fills),
            ))
            for segment_name, (segment_start, segment_end) in SEGMENTS.items():
                segment = _segment_metrics(trades, segment_start, segment_end)
                metrics.update({f"{segment_name}_{name}": value for name, value in segment.items()})
            metrics.update({
                f"oos_{name}": value
                for name, value in _segment_metrics(
                    trades, date(2021, 1, 1), date(2026, 12, 31)
                ).items()
            })
            yearly = yearly_event_rows(candidate_id, trades)
            metrics["positive_years_2021_2026"] = sum(
                int(row["year"]) >= 2021 and float(row["average_return"]) > 0.0
                for row in yearly
            )
            row = {
                "candidate_id": candidate_id,
                "selection_variant": selection,
                "entry_variant": entry,
                "exit_variant": exit_variant,
                **metrics,
            }
            comparison_rows.append(row)
            yearly_rows.extend(yearly)
            reasons = Counter(
                fill.reason or "unknown"
                for fill in result.fills
                if fill.side == OrderSide.SELL
            )
            exit_rows.extend({
                "candidate_id": candidate_id,
                "reason": reason,
                "count": count,
            } for reason, count in reasons.items())
            gap_rejections = [] if gap_guard is None else gap_guard.rejections
            _write_candidate_outputs(
                output / "candidates" / candidate_id,
                result,
                trades,
                spec,
                exit_params,
                gap_rejections,
            )
            run_cache[key] = row
            return row

        selection_rows = [
            run_candidate(variant, "next_open", "hold20_stop7")
            for variant in SELECTION_VARIANTS
        ]
        selection_decision = select_stage_winner(
            selection_rows,
            baseline_id=_candidate_id("baseline_rank", "next_open", "hold20_stop7"),
        )
        selected_selection = next(
            row["selection_variant"]
            for row in selection_rows
            if row["candidate_id"] == selection_decision["winner_id"]
        )
        entry_rows = [
            run_candidate(selected_selection, variant, "hold20_stop7")
            for variant in ENTRY_VARIANTS
        ]
        entry_decision = select_stage_winner(
            entry_rows,
            baseline_id=_candidate_id(selected_selection, "next_open", "hold20_stop7"),
        )
        selected_entry = next(
            row["entry_variant"]
            for row in entry_rows
            if row["candidate_id"] == entry_decision["winner_id"]
        )
        exit_candidates = [
            run_candidate(selected_selection, selected_entry, variant)
            for variant in EXIT_VARIANTS
        ]
        exit_decision = select_stage_winner(
            exit_candidates,
            baseline_id=_candidate_id(selected_selection, selected_entry, "hold20_stop7"),
        )
        selected_row = next(
            row for row in exit_candidates
            if row["candidate_id"] == exit_decision["winner_id"]
        )
        upgrade = evaluate_upgrade_gates(selected_row, d17_baseline)
        decisions = {
            "selection": selection_decision,
            "entry": entry_decision,
            "exit": exit_decision,
            "d18_selected_candidate": selected_row["candidate_id"],
            "upgrade": upgrade,
            "official_strategy": (
                selected_row["candidate_id"]
                if upgrade["passed"]
                else "d17_cash_value_breadth_rebound_technical"
            ),
        }
        comparison = pd.DataFrame(comparison_rows).sort_values("candidate_id")
        yearly = pd.DataFrame(yearly_rows)
        if not yearly.empty:
            yearly = yearly.sort_values(["strategy_id", "year"])
        exits = pd.DataFrame(exit_rows)
        if not exits.empty:
            exits = exits.sort_values(["candidate_id", "reason"])
        comparison.to_csv(output / "comparison.csv", index=False)
        yearly.to_csv(output / "yearly.csv", index=False)
        exits.to_csv(output / "exit_reasons.csv", index=False)
        (output / "stage_decisions.json").write_text(
            json.dumps(_json_safe(decisions), ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        code_hashes = _runtime_code_hashes()
        d18_code = Path(__file__).resolve()
        code_hashes["research/strategy_one_optimization.py"] = _sha256(d18_code)
        dependencies = {
            "d6_manifest_sha256": _sha256(d6_manifest),
            "d13_manifest_sha256": _sha256(d13_manifest),
            "d17_manifest_sha256": _sha256(d17_manifest),
            "candidate_cache_sha256": _sha256(candidate_cache),
            "runtime_code_files": code_hashes,
        }
        audit = {
            "passed": bool(
                len(comparison) == len(run_cache)
                and not comparison.candidate_id.duplicated().any()
                and len(selection_rows) == len(SELECTION_VARIANTS)
                and len(entry_rows) == len(ENTRY_VARIANTS)
                and len(exit_candidates) == len(EXIT_VARIANTS)
            ),
            "sequential_design": True,
            "candidate_count": len(comparison),
            "decisions": decisions,
        }
        manifest = {
            "version": STUDY_VERSION,
            "status": "complete",
            "period": {"start": start.isoformat(), "end": end.isoformat()},
            "inputs": {
                "database": str(settings.db_path.resolve()),
                "database_version": repository.data_version(),
                "candidate_cache": str(candidate_cache.resolve()),
                **dependencies,
            },
            "research_order": ["selection", "entry", "exit"],
            "segments": {
                name: {"start": bounds[0].isoformat(), "end": bounds[1].isoformat()}
                for name, bounds in SEGMENTS.items()
            },
            "audit": audit,
            "evidence_status": (
                "retrospective, history-mined robustness study; final audit is not untouched out-of-sample"
            ),
        }
        (output / "audit.json").write_text(
            json.dumps(_json_safe(audit), ensure_ascii=False, indent=2), encoding="utf-8"
        )
        (output / "manifest.json").write_text(
            json.dumps(_json_safe(manifest), ensure_ascii=False, indent=2), encoding="utf-8"
        )
        print(json.dumps({
            "stage": "complete",
            "selected": selected_row["candidate_id"],
            "upgraded": upgrade["passed"],
        }, ensure_ascii=False), flush=True)
        return {
            "comparison": comparison,
            "yearly": yearly,
            "audit": audit,
        }
    finally:
        repository.close()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--d6-manifest", required=True, type=Path)
    parser.add_argument("--d13-manifest", required=True, type=Path)
    parser.add_argument("--d17-manifest", required=True, type=Path)
    parser.add_argument("--start", type=date.fromisoformat, default=START_DATE)
    parser.add_argument("--end", type=date.fromisoformat, default=END_DATE)
    values = parser.parse_args()
    run_study(
        output=values.output,
        d6_manifest=values.d6_manifest,
        d13_manifest=values.d13_manifest,
        d17_manifest=values.d17_manifest,
        start=values.start,
        end=values.end,
        settings=QuantSettings(db_path=values.db, runs_path=values.output / "runs"),
    )


def exit_variant_params(variant: str) -> dict[str, float | int]:
    """Return an isolated copy of one preregistered exit configuration."""
    if variant not in EXIT_VARIANTS:
        raise ValueError(f"unknown exit variant: {variant}")
    return dict(EXIT_VARIANTS[variant])


def entry_gap_allowed(
    signal_close: float,
    next_open: float,
    *,
    lower: float = -0.03,
    upper: float = 0.02,
) -> bool:
    """Return whether a next-open fill lies inside the frozen gap band."""
    try:
        close = float(signal_close)
        open_price = float(next_open)
    except (TypeError, ValueError):
        return False
    if (
        not math.isfinite(close)
        or not math.isfinite(open_price)
        or close <= 0.0
        or open_price <= 0.0
        or lower > upper
    ):
        return False
    gap = open_price / close - 1.0
    return lower <= gap <= upper


class NextOpenGapGuard:
    """Filter next-open entry orders using information known at that open.

    The backtest signal provider runs after the signal close, so the wrapper
    looks up only the immediately following session's opening print.  This is
    a conditional-open execution simulation; no high, low, or close from the
    execution session is inspected.
    """

    def __init__(
        self,
        executor: Callable[[date, Any, Any], list[OrderRequest]],
        trade_dates: Sequence[date],
        *,
        lower: float = -0.03,
        upper: float = 0.02,
    ) -> None:
        self._executor = executor
        dates = list(trade_dates)
        self._next_date = {
            current: following
            for current, following in zip(dates, dates[1:])
        }
        self._lower = lower
        self._upper = upper
        self.rejections: list[dict[str, object]] = []

    def __call__(self, trade_date: date, portfolio: Any, market: Any) -> list[OrderRequest]:
        orders = self._executor(trade_date, portfolio, market)
        next_date = self._next_date.get(trade_date)
        accepted: list[OrderRequest] = []
        for order in orders:
            if order.side != OrderSide.BUY:
                accepted.append(order)
                continue
            current_bar = market.bar(trade_date, order.ts_code)
            next_bar = market.bar(next_date, order.ts_code) if next_date else None
            allowed = bool(
                current_bar is not None
                and next_bar is not None
                and entry_gap_allowed(
                    current_bar.get("close"),
                    next_bar.get("open"),
                    lower=self._lower,
                    upper=self._upper,
                )
            )
            if allowed:
                accepted.append(order)
            else:
                self.rejections.append({
                    "signal_date": trade_date,
                    "execution_date": next_date,
                    "ts_code": order.ts_code,
                    "reason": "gap_guard",
                })
        return accepted


def add_candle_quality_features(frame: pd.DataFrame) -> pd.DataFrame:
    """Add same-session candle position and upper-shadow ratios."""
    required = {
        "continuous_open",
        "continuous_high",
        "continuous_low",
        "continuous_close",
    }
    missing = required.difference(frame.columns)
    if missing:
        raise ValueError(f"missing OHLC columns: {sorted(missing)}")
    result = frame.copy()
    open_price = pd.to_numeric(result.continuous_open, errors="coerce")
    high = pd.to_numeric(result.continuous_high, errors="coerce")
    low = pd.to_numeric(result.continuous_low, errors="coerce")
    close = pd.to_numeric(result.continuous_close, errors="coerce")
    candle_range = (high - low).where(high.gt(low))
    result["close_location"] = (close - low) / candle_range
    upper_anchor = pd.concat([open_price, close], axis=1).max(axis=1)
    result["upper_shadow_ratio"] = (high - upper_anchor) / candle_range
    return result


def apply_selection_variant(frame: pd.DataFrame, variant: str) -> pd.DataFrame:
    """Apply one preregistered quality filter inside the frozen D17 gate."""
    if variant not in SELECTION_VARIANTS:
        raise ValueError(f"unknown selection variant: {variant}")
    required = {
        "volume_ratio_ma5",
        "daily_return_pct",
        "close_location",
        "upper_shadow_ratio",
        "distance_to_ma5_pct",
        "days_since_cross",
    }
    missing = required.difference(frame.columns)
    if missing:
        raise ValueError(f"missing selection columns: {sorted(missing)}")
    result = apply_candidate_gate(
        frame,
        "cash_value_breadth_rebound_technical",
    )
    baseline = result.entry_hit.fillna(False).astype(bool)
    volume = pd.to_numeric(result.volume_ratio_ma5, errors="coerce")
    daily_return = pd.to_numeric(result.daily_return_pct, errors="coerce")
    close_location = pd.to_numeric(result.close_location, errors="coerce")
    upper_shadow = pd.to_numeric(result.upper_shadow_ratio, errors="coerce")
    days_since_cross = pd.to_numeric(result.days_since_cross, errors="coerce")
    moderate_volume = volume.gt(1.0) & volume.le(1.8)
    candle_quality = (
        daily_return.between(0.0, 5.0, inclusive="both")
        & close_location.ge(0.60)
        & upper_shadow.le(0.35)
    )
    if variant == "baseline_rank":
        selected = baseline
    elif variant == "moderate_volume":
        selected = baseline & moderate_volume
    elif variant == "candle_quality":
        selected = baseline & candle_quality
    else:
        selected = (
            baseline
            & moderate_volume
            & candle_quality
            & days_since_cross.le(1.0)
        )
    result["entry_hit"] = selected.fillna(False).astype(bool)
    result["rank_score"] = pd.to_numeric(
        result.technical_score,
        errors="coerce",
    )
    return result


if __name__ == "__main__":
    main()
