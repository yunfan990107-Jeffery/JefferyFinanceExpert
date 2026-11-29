"""D20 Strategy One research: death-cross double-five with a cash buffer."""

from __future__ import annotations

import argparse
from collections import Counter
from collections.abc import Callable, Mapping
from datetime import date, timedelta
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
from core.quant.engine.corporate_actions import CorporateActionBook
from core.quant.engine.costs import CostModel
from core.quant.research.cash_breadth_reversal_backtest import (
    END_DATE,
    START_DATE,
    _json_safe,
    _runtime_code_hashes,
    _strategy,
)
from core.quant.research.matrix import (
    ENGINE_BAR_COLUMNS,
    _benchmark,
    closed_episode_rows,
    count_entry_signals,
    event_metrics,
)
from core.quant.research.reversal_matrix import add_signal_dates, yearly_event_rows
from core.quant.research.strategy_one_d19 import (
    ADVANCER_Q80,
    FIXED_EXIT_PARAMS,
    MA60_Q60,
    RegimePositionCap,
    _portfolio_segment_metrics,
    _prepare_candidates,
    _strategy_frame,
    apply_market_variant,
)
from core.quant.research.strategy_one_optimization import (
    SEGMENTS,
    _StrategyOneExitRules,
    _segment_metrics,
)
from core.quant.service import _SignalExecutor, _factor_warmup_start, _reset_order_counter
from core.quant.strategy.evaluator import build_signal_frame


D20_VARIANTS = (
    "d19_baseline",
    "death_cross_full_weight",
    "death_cross_cash_buffer",
)
TARGET_WEIGHTS = {
    "d19_baseline": 0.10,
    "death_cross_full_weight": 0.10,
    "death_cross_cash_buffer": 0.08,
}
STUDY_VERSION = "strategy-one-optimization.d20.v1"
BASELINE_PARITY_FIELDS = (
    "annualized_return",
    "max_drawdown",
    "sharpe",
    "profit_factor",
    "closed_event_count",
    "average_event_return",
    "event_win_rate",
)
BASELINE_PARITY_ABS_TOL = 1e-9


def _d20_warmup_start(repository: Any, spec: Any, start: date) -> date:
    """Reserve enough prior sessions for both declared factors and MA20."""
    factor_start = _factor_warmup_start(repository, spec, start)
    prior_dates = repository.load_trade_dates(
        start - timedelta(days=730),
        start - timedelta(days=1),
    )
    if not prior_dates:
        return factor_start
    ma_start = prior_dates[-20] if len(prior_dates) >= 20 else prior_dates[0]
    return min(factor_start, ma_start)


def _finite(row: Mapping[str, Any], field: str) -> float:
    try:
        value = float(row[field])
    except (KeyError, TypeError, ValueError):
        return float("nan")
    return value if math.isfinite(value) else float("nan")


def strategy_for_variant(variant: str):
    """Return the frozen ten-slot strategy specification for one D20 variant."""
    if variant not in D20_VARIANTS:
        raise ValueError(f"unknown D20 variant: {variant}")
    spec, _ = _strategy(variant, "fixed20_stop7", max_positions=10)
    if spec.portfolio is None:
        raise ValueError("D20 strategy requires a portfolio specification")
    portfolio = spec.portfolio.model_copy(
        update={"target_weight": TARGET_WEIGHTS[variant]}
    )
    return spec.model_copy(update={"portfolio": portfolio})


def evaluate_d20_upgrade(
    candidate: Mapping[str, Any],
    baseline: Mapping[str, Any],
) -> dict[str, Any]:
    """Apply the frozen D20 promotion gates relative to the reproduced D19."""
    gates = {
        "annualized_return_gt_d19": (
            _finite(candidate, "annualized_return")
            > _finite(baseline, "annualized_return")
        ),
        "max_drawdown_lt_d19": (
            _finite(candidate, "max_drawdown")
            < _finite(baseline, "max_drawdown")
        ),
        "sharpe_gt_d19": _finite(candidate, "sharpe") > _finite(baseline, "sharpe"),
        "profit_factor_gt_d19": (
            _finite(candidate, "profit_factor") > _finite(baseline, "profit_factor")
        ),
        "closed_trades_ge_500": _finite(candidate, "closed_event_count") >= 500,
        "positive_years_2021_2026_ge_5": (
            _finite(candidate, "positive_years_2021_2026") >= 5
        ),
        "oos_closed_trades_ge_100": (
            _finite(candidate, "oos_closed_event_count") >= 100
        ),
        "discovery_average_gt_zero": (
            _finite(candidate, "discovery_average_event_return") > 0
        ),
        "confirmation_average_gt_zero": (
            _finite(candidate, "confirmation_average_event_return") > 0
        ),
        "final_average_gt_zero": _finite(candidate, "final_average_event_return") > 0,
    }
    return {"passed": bool(all(gates.values())), "gates": gates}


def select_official(
    rows: list[Mapping[str, Any]],
    baseline: Mapping[str, Any],
) -> dict[str, Any]:
    """Promote only the preregistered cash-buffer candidate when all gates pass."""
    candidate_ids = [str(row.get("candidate_id")) for row in rows]
    if len(candidate_ids) != len(D20_VARIANTS) or set(candidate_ids) != set(
        D20_VARIANTS
    ):
        raise ValueError("rows must contain each frozen D20 candidates exactly once")
    by_id = {str(row["candidate_id"]): row for row in rows}
    selected = by_id["death_cross_cash_buffer"]
    upgrade = evaluate_d20_upgrade(selected, baseline)
    return {
        "selected_candidate": "death_cross_cash_buffer",
        "upgrade": upgrade,
        "official_strategy": (
            "death_cross_cash_buffer" if upgrade["passed"] else "d19_baseline"
        ),
    }


def build_audit(
    rows: pd.DataFrame,
    baseline_reproduced: bool,
    decision: Mapping[str, Any],
) -> dict[str, Any]:
    """Build the structural audit independent of whether the upgrade passes."""
    candidate_ids = rows.get("candidate_id", pd.Series(dtype=object)).astype(str)
    exact_candidates = bool(
        len(candidate_ids) == len(D20_VARIANTS)
        and not candidate_ids.duplicated().any()
        and set(candidate_ids) == set(D20_VARIANTS)
    )
    decision_present = bool(
        isinstance(decision.get("upgrade"), Mapping)
        and "passed" in decision["upgrade"]
    )
    return {
        "passed": bool(exact_candidates and baseline_reproduced and decision_present),
        "candidate_count": int(len(candidate_ids)),
        "exact_candidate_set": exact_candidates,
        "baseline_reproduced": bool(baseline_reproduced),
        "decision_present": decision_present,
        "decisions": dict(decision),
    }


def build_entry_ma_state(
    bars: pd.DataFrame,
    keys: pd.DataFrame,
) -> pd.DataFrame:
    """Build point-in-time MA5/MA20 values only for requested stock-date keys."""
    bar_columns = {"ts_code", "trade_date", "continuous_close"}
    missing_bars = bar_columns.difference(bars.columns)
    if missing_bars:
        raise ValueError(f"missing bar columns: {sorted(missing_bars)}")
    key_columns = {"ts_code", "trade_date"}
    missing_keys = key_columns.difference(keys.columns)
    if missing_keys:
        raise ValueError(f"missing key columns: {sorted(missing_keys)}")

    work = bars[["ts_code", "trade_date", "continuous_close"]].copy()
    work = work.sort_values(["ts_code", "trade_date"], kind="mergesort")
    grouped = work.groupby("ts_code", sort=False)["continuous_close"]
    work["ma5"] = grouped.transform(
        lambda values: values.rolling(5, min_periods=5).mean()
    )
    work["ma20"] = grouped.transform(
        lambda values: values.rolling(20, min_periods=20).mean()
    )
    return keys[["ts_code", "trade_date"]].merge(
        work[["ts_code", "trade_date", "ma5", "ma20"]],
        on=["ts_code", "trade_date"],
        how="left",
        validate="one_to_one",
    )


def apply_entry_variant(
    frame: pd.DataFrame,
    state: pd.DataFrame,
    variant: str,
) -> pd.DataFrame:
    """Apply the frozen D20 entry gate without changing candidate ranking."""
    if variant not in D20_VARIANTS:
        raise ValueError(f"unknown D20 variant: {variant}")
    required_frame = {"ts_code", "trade_date", "entry_hit", "rank_score"}
    missing_frame = required_frame.difference(frame.columns)
    if missing_frame:
        raise ValueError(f"missing candidate columns: {sorted(missing_frame)}")
    required_state = {"ts_code", "trade_date", "ma5", "ma20"}
    missing_state = required_state.difference(state.columns)
    if missing_state:
        raise ValueError(f"missing MA state columns: {sorted(missing_state)}")

    result = frame.copy()
    if variant == "d19_baseline":
        return result

    ma_state = state[["ts_code", "trade_date", "ma5", "ma20"]].copy()
    ma_state["death_cross"] = ma_state.ma5.lt(ma_state.ma20)
    result = result.merge(
        ma_state[["ts_code", "trade_date", "death_cross"]],
        on=["ts_code", "trade_date"],
        how="left",
        validate="one_to_one",
    )
    result["entry_hit"] = (
        result.entry_hit.fillna(False).astype(bool)
        & result.death_cross.fillna(False).astype(bool)
    )
    return result.drop(columns="death_cross")


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _write_candidate(
    directory: Path,
    result: Any,
    trades: list[dict[str, Any]],
    spec: Any,
    *,
    variant: str,
) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    result.equity_curve.reset_index().to_csv(directory / "equity.csv", index=False)
    pd.DataFrame(trades).to_csv(directory / "trades.csv", index=False)
    payload = spec.model_dump(mode="json", by_alias=True, exclude_none=True)
    payload["d20_variant"] = variant
    payload["d20_death_cross_required"] = variant != "d19_baseline"
    payload["d20_target_weight"] = TARGET_WEIGHTS[variant]
    (directory / "strategy.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


def _baseline_parity(
    reproduced: Mapping[str, Any],
    expected: Mapping[str, Any],
) -> tuple[bool, dict[str, Any]]:
    details: dict[str, Any] = {}
    passed = True
    for field in BASELINE_PARITY_FIELDS:
        actual = _finite(reproduced, field)
        target = _finite(expected, field)
        matches = bool(
            math.isfinite(actual)
            and math.isfinite(target)
            and math.isclose(
                actual,
                target,
                rel_tol=BASELINE_PARITY_ABS_TOL,
                abs_tol=BASELINE_PARITY_ABS_TOL,
            )
        )
        details[field] = {
            "reproduced": actual,
            "expected": target,
            "absolute_difference": abs(actual - target),
            "matches": matches,
        }
        passed = passed and matches
    return passed, details


def run_study(
    *,
    output: Path,
    d19_manifest: Path,
    start: date = START_DATE,
    end: date = END_DATE,
    settings: QuantSettings | None = None,
) -> dict[str, object]:
    """Run the three frozen D20 portfolio candidates and audit promotion."""
    settings = settings or QuantSettings.from_env()
    d19 = json.loads(d19_manifest.read_text(encoding="utf-8"))
    d19_audit = d19.get("audit", {})
    d19_decisions = d19_audit.get("decisions", {})
    if (
        d19.get("status") != "complete"
        or not d19_audit.get("passed")
        or d19_decisions.get("official_strategy")
        != "union_low_mid_5slot__fixed20_stop7"
    ):
        raise ValueError("D19 manifest must be complete, audited, and promoted")

    cache = Path(d19["inputs"]["candidate_cache"])
    if _sha256(cache) != d19["inputs"]["candidate_cache_sha256"]:
        raise ValueError("D19 candidate cache hash mismatch")
    d19_comparison = pd.read_csv(d19_manifest.parent / "comparison.csv")
    baseline_rows = d19_comparison.loc[
        d19_comparison.candidate_id.eq("union_low_mid_5slot__fixed20_stop7")
    ]
    if len(baseline_rows) != 1:
        raise ValueError("D19 comparison must contain exactly one official baseline")
    expected_baseline = baseline_rows.iloc[0].to_dict()

    output.mkdir(parents=True, exist_ok=True)
    repository = QuantRepository(settings.db_path, read_only=True)
    try:
        master = strategy_for_variant("d19_baseline")
        warmup = _d20_warmup_start(repository, master, start)
        factor_bars = repository.load_standard_bars(warmup, end)
        bars = factor_bars.loc[
            factor_bars.trade_date.ge(start), ENGINE_BAR_COLUMNS
        ].copy()
        signal_frame = build_signal_frame(
            master,
            factor_bars,
            cache_dir=settings.db_path.parent / "factor_cache",
        )
        market = repository.load_market_states(start, end, "market.v1")
        candidates = _prepare_candidates(pd.read_parquet(cache), market)
        market_gated = apply_market_variant(candidates, "union_low_mid_5slot")
        entry_keys = market_gated.loc[
            market_gated.entry_hit.fillna(False).astype(bool),
            ["ts_code", "trade_date"],
        ].drop_duplicates()
        ma_state = build_entry_ma_state(factor_bars, entry_keys)

        costs = CostModel.load_defaults()
        actions = CorporateActionBook(repository.load_corporate_actions(start, end))
        benchmark = _benchmark(repository, start, end)
        strong_only_dates = set(
            market_gated.loc[
                market_gated.strong_only_day.fillna(False).astype(bool),
                "trade_date",
            ]
        )
        comparison_rows: list[dict[str, Any]] = []
        yearly_rows: list[dict[str, Any]] = []
        exit_rows: list[dict[str, Any]] = []

        for variant in D20_VARIANTS:
            print(
                json.dumps({"stage": "candidate", "candidate_id": variant}),
                flush=True,
            )
            spec = strategy_for_variant(variant)
            gated = apply_entry_variant(market_gated, ma_state, variant)
            frame = _strategy_frame(signal_frame, gated)
            rules = _StrategyOneExitRules(
                spec,
                frame,
                bars,
                params=FIXED_EXIT_PARAMS,
            )
            raw_executor = _SignalExecutor(spec, frame, rules, costs)
            executor: Callable[[date, Any, Any], list[OrderRequest]] = (
                RegimePositionCap(raw_executor, strong_only_dates)
            )
            _reset_order_counter()
            signal_count = count_entry_signals(spec, frame, start)
            result = BacktestEngine(
                bars,
                1_000_000.0,
                costs,
                valuation_field="close",
                corporate_actions=actions,
            ).run(executor)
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
            metrics.update(
                event_metrics(
                    trades,
                    signal_count=signal_count,
                    buy_event_count=sum(
                        fill.side == OrderSide.BUY for fill in result.fills
                    ),
                )
            )
            for segment, (segment_start, segment_end) in SEGMENTS.items():
                segment_values = _segment_metrics(
                    trades, segment_start, segment_end
                )
                metrics.update({
                    f"{segment}_{name}": value
                    for name, value in segment_values.items()
                })
                portfolio_values = _portfolio_segment_metrics(
                    result.equity_curve, segment_start, segment_end
                )
                metrics.update({
                    f"{segment}_{name}": value
                    for name, value in portfolio_values.items()
                })
            oos = _segment_metrics(
                trades, date(2021, 1, 1), date(2026, 12, 31)
            )
            metrics.update({f"oos_{name}": value for name, value in oos.items()})
            yearly = yearly_event_rows(variant, trades)
            metrics["positive_years_2021_2026"] = sum(
                int(row["year"]) >= 2021 and float(row["average_return"]) > 0
                for row in yearly
            )
            comparison_rows.append({
                "candidate_id": variant,
                "death_cross_required": variant != "d19_baseline",
                "max_positions": 10,
                "target_weight": TARGET_WEIGHTS[variant],
                **metrics,
            })
            yearly_rows.extend(yearly)
            reasons = Counter(
                fill.reason or "unknown"
                for fill in result.fills
                if fill.side == OrderSide.SELL
            )
            exit_rows.extend({
                "candidate_id": variant,
                "reason": reason,
                "count": count,
            } for reason, count in reasons.items())
            _write_candidate(
                output / "candidates" / variant,
                result,
                trades,
                spec,
                variant=variant,
            )

        comparison = pd.DataFrame(comparison_rows)
        comparison["candidate_order"] = comparison.candidate_id.map(
            {name: index for index, name in enumerate(D20_VARIANTS)}
        )
        comparison = comparison.sort_values("candidate_order").drop(
            columns="candidate_order"
        )
        baseline = comparison.loc[
            comparison.candidate_id.eq("d19_baseline")
        ].iloc[0].to_dict()
        baseline_reproduced, parity = _baseline_parity(
            baseline, expected_baseline
        )
        decisions = select_official(
            comparison.to_dict(orient="records"), expected_baseline
        )
        audit = build_audit(comparison, baseline_reproduced, decisions)
        audit["baseline_parity"] = parity
        audit["sequential_design"] = True
        if not audit["passed"]:
            decisions["official_strategy"] = "d19_baseline"
            decisions["promotion_blocked_by_audit"] = True
            audit["decisions"] = decisions

        yearly = pd.DataFrame(yearly_rows)
        exits = pd.DataFrame(exit_rows)
        comparison.to_csv(output / "comparison.csv", index=False)
        yearly.to_csv(output / "yearly.csv", index=False)
        exits.to_csv(output / "exit_reasons.csv", index=False)
        (output / "stage_decisions.json").write_text(
            json.dumps(_json_safe(decisions), ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        (output / "audit.json").write_text(
            json.dumps(_json_safe(audit), ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        code_hashes = _runtime_code_hashes()
        code_hashes["research/strategy_one_d19.py"] = _sha256(
            Path(__file__).with_name("strategy_one_d19.py")
        )
        code_hashes["research/strategy_one_d20.py"] = _sha256(Path(__file__))
        manifest = {
            "version": STUDY_VERSION,
            "status": "complete",
            "period": {"start": start.isoformat(), "end": end.isoformat()},
            "inputs": {
                "database": str(settings.db_path.resolve()),
                "database_version": repository.data_version(),
                "d19_manifest": str(d19_manifest.resolve()),
                "d19_manifest_sha256": _sha256(d19_manifest),
                "candidate_cache": str(cache.resolve()),
                "candidate_cache_sha256": _sha256(cache),
                "runtime_code_files": code_hashes,
            },
            "frozen_parameters": {
                "market_variant": "union_low_mid_5slot",
                "advancer_q80": ADVANCER_Q80,
                "above_ma60_q60": MA60_Q60,
                "death_cross_rule": "ma5_lt_ma20",
                "target_weights": TARGET_WEIGHTS,
                "stop_loss_pct": FIXED_EXIT_PARAMS["stop_loss_pct"],
                "max_holding_days": FIXED_EXIT_PARAMS["max_holding_days"],
            },
            "research_order": list(D20_VARIANTS),
            "audit": audit,
            "evidence_status": (
                "retrospective segmented portfolio backtest; all years were "
                "observed during candidate generation"
            ),
        }
        (output / "manifest.json").write_text(
            json.dumps(_json_safe(manifest), ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        return {
            "comparison": comparison,
            "yearly": yearly,
            "audit": audit,
            "decisions": decisions,
        }
    finally:
        repository.close()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--d19-manifest", required=True, type=Path)
    parser.add_argument("--start", type=date.fromisoformat, default=START_DATE)
    parser.add_argument("--end", type=date.fromisoformat, default=END_DATE)
    args = parser.parse_args()
    run_study(
        output=args.output,
        d19_manifest=args.d19_manifest,
        start=args.start,
        end=args.end,
        settings=QuantSettings(db_path=args.db, runs_path=args.output / "runs"),
    )


if __name__ == "__main__":
    main()
