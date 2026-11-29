"""D24 Strategy One research: staged volume-price and MACD exhaustion exits."""

from __future__ import annotations

import argparse
from collections import Counter
from collections.abc import Callable, Collection, Iterable, Mapping
from dataclasses import asdict
from datetime import date, timedelta
import hashlib
import json
import math
from pathlib import Path
from typing import Any

import pandas as pd

from core.quant.analytics.metrics import compute_metrics
from core.quant.config import QuantSettings
from core.quant.contracts import Fill, OrderRequest, OrderSide
from core.quant.data.repository import QuantRepository
from core.quant.engine.backtest import BacktestEngine
from core.quant.engine.corporate_actions import CorporateActionBook
from core.quant.engine.corporate_actions import CorporateActionEvent
from core.quant.engine.costs import CostModel
from core.quant.research.cash_breadth_reversal_backtest import (
    END_DATE,
    START_DATE,
    _json_safe,
    _runtime_code_hashes,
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
    RegimePositionCap,
    _prepare_candidates,
    _strategy_frame,
    apply_market_variant,
)
from core.quant.research.strategy_one_d21 import (
    _baseline_parity,
    _d21_warmup_start,
    apply_ranking_variant,
    build_rank_state,
    portfolio_segment_metrics,
)
from core.quant.research.strategy_one_d23 import (
    RecentCohortPositionCap,
    _candidate_strategy_payload as d23_strategy_payload,
    strategy_for_d23_variant,
)
from core.quant.research.strategy_one_optimization import SEGMENTS, _segment_metrics
from core.quant.service import _SignalExecutor, _reset_order_counter
from core.quant.strategy.staged_exhaustion_exit import (
    DEFAULT_STAGED_EXIT_PARAMS,
    StagedExhaustionExitRules,
    prepare_staged_exit_frame,
)


D24_VARIANTS = (
    "d23_baseline",
    "volume_exhaustion_staged",
    "macd_divergence_staged",
    "union_staged",
)
D23_OFFICIAL_ID = "recent_cohort_any_loss_cap5"
STUDY_VERSION = "strategy-one-optimization.d24.v1"
_SINGLE_SIGNAL_VARIANTS = D24_VARIANTS[1:3]
_REQUIRED_OUTPUTS = {
    "comparison.csv",
    "yearly.csv",
    "exit_reasons.csv",
    "partial_exit_legs.csv",
    "trigger_audit.csv",
    "stage_decisions.json",
    "audit.json",
    "manifest.json",
}
_PARTIAL_EXIT_REASONS = frozenset(
    {
        "macd_top_divergence_stage1",
        "volume_price_exhaustion_stage1",
        "ma5_macd_confirmation_stage2",
    }
)
_PARTIAL_EXIT_COLUMNS = (
    "candidate_id",
    "order_id",
    "ts_code",
    "signal_date",
    "trade_date",
    "reason",
    "quantity",
    "price",
    "commission",
    "stamp_duty",
    "transfer_fee",
    "slippage",
    "total_fees",
    "cumulative_initial_fraction",
)


def _finite(row: Mapping[str, Any], field: str) -> float:
    try:
        value = float(row[field])
    except (KeyError, TypeError, ValueError):
        return float("nan")
    return value if math.isfinite(value) else float("nan")


def partial_exit_leg_rows(
    candidate_id: str,
    fills: Iterable[Fill],
    orders: Iterable[OrderRequest],
    corporate_actions: Iterable[CorporateActionEvent] | None = None,
) -> list[dict[str, Any]]:
    """Return auditable partial-exit fills and their cumulative sold fraction."""

    ordered_fills = sorted(fills, key=lambda item: (item.trade_date, item.order_id))
    orders_by_id = {order.order_id: order for order in orders}
    actions_by_date: dict[date, list[CorporateActionEvent]] = {}
    for action in corporate_actions or ():
        actions_by_date.setdefault(action.effective_date, []).append(action)

    open_shares: dict[str, int] = {}
    effective_initial_shares: dict[str, int] = {}
    cumulative_sold: dict[str, int] = {}
    rows: list[dict[str, Any]] = []
    action_dates = sorted(actions_by_date)
    action_index = 0

    for fill in ordered_fills:
        while action_index < len(action_dates) and action_dates[action_index] <= fill.trade_date:
            for action in actions_by_date[action_dates[action_index]]:
                if open_shares.get(action.ts_code, 0) <= 0:
                    continue
                shares = max(int(action.stock_shares), 0)
                open_shares[action.ts_code] += shares
                effective_initial_shares[action.ts_code] += shares
            action_index += 1

        code = fill.ts_code
        quantity = int(fill.quantity)
        if fill.side == OrderSide.BUY:
            if open_shares.get(code, 0) <= 0:
                open_shares[code] = 0
                effective_initial_shares[code] = 0
                cumulative_sold[code] = 0
            open_shares[code] += quantity
            effective_initial_shares[code] += quantity
            continue

        if fill.side != OrderSide.SELL or open_shares.get(code, 0) <= 0:
            continue
        cumulative_sold[code] = cumulative_sold.get(code, 0) + quantity
        open_shares[code] = max(open_shares[code] - quantity, 0)
        reason = fill.reason or "unknown"
        if reason in _PARTIAL_EXIT_REASONS:
            order = orders_by_id.get(fill.order_id)
            denominator = effective_initial_shares.get(code, 0)
            rows.append(
                {
                    "candidate_id": candidate_id,
                    "order_id": fill.order_id,
                    "ts_code": code,
                    "signal_date": (
                        order.signal_date.isoformat() if order is not None else None
                    ),
                    "trade_date": fill.trade_date.isoformat(),
                    "reason": reason,
                    "quantity": quantity,
                    "price": float(fill.price),
                    "commission": float(fill.commission),
                    "stamp_duty": float(fill.stamp_duty),
                    "transfer_fee": float(fill.transfer_fee),
                    "slippage": float(fill.slippage),
                    "total_fees": float(
                        fill.commission
                        + fill.stamp_duty
                        + fill.transfer_fee
                        + abs(fill.slippage)
                    ),
                    "cumulative_initial_fraction": (
                        min(cumulative_sold[code] / denominator, 1.0)
                        if denominator > 0
                        else float("nan")
                    ),
                }
            )
        if open_shares[code] == 0:
            open_shares.pop(code, None)
            effective_initial_shares.pop(code, None)
            cumulative_sold.pop(code, None)
    return rows


def strategy_for_d24_variant(variant: str):
    """Return the unchanged D23 entry and portfolio specification."""

    if variant not in D24_VARIANTS:
        raise ValueError(f"unknown D24 variant: {variant}")
    return strategy_for_d23_variant(D23_OFFICIAL_ID)


def _candidate_strategy_payload(spec: Any, variant: str) -> dict[str, Any]:
    if variant not in D24_VARIANTS:
        raise ValueError(f"unknown D24 variant: {variant}")
    payload = d23_strategy_payload(spec, D23_OFFICIAL_ID)
    payload.update(
        {
            "d24_variant": variant,
            "d24_exit_params": asdict(DEFAULT_STAGED_EXIT_PARAMS),
            "d24_partial_fractions": [1.0 / 3.0, 1.0 / 2.0],
        }
    )
    return payload


def _manifest_payload(
    *,
    start: date,
    end: date,
    database: Path,
    database_version: str,
    d23_manifest: Path,
    d23_manifest_sha256: str,
    candidate_cache: Path,
    candidate_cache_sha256: str,
    runtime_code_files: Mapping[str, str],
    trigger_audit: Mapping[str, Mapping[str, int]],
    audit: Mapping[str, Any],
) -> dict[str, Any]:
    return {
        "version": STUDY_VERSION,
        "status": "complete",
        "period": {"start": start.isoformat(), "end": end.isoformat()},
        "inputs": {
            "database": str(database.resolve()),
            "database_version": database_version,
            "d23_manifest": str(d23_manifest.resolve()),
            "d23_manifest_sha256": d23_manifest_sha256,
            "candidate_cache": str(candidate_cache.resolve()),
            "candidate_cache_sha256": candidate_cache_sha256,
            "runtime_code_files": dict(runtime_code_files),
        },
        "frozen_parameters": {
            "exit_params": asdict(DEFAULT_STAGED_EXIT_PARAMS),
            "partial_fractions": [1.0 / 3.0, 1.0 / 2.0],
            "discovery_min_baseline_trade_fraction": 0.85,
            "discovery_min_baseline_annualized_fraction": 0.95,
            "discovery_min_stage1_fills": 1,
            "promotion_min_baseline_annualized_fraction": 0.95,
            "promotion_min_baseline_episode_fraction": 0.85,
            "target_weight": 0.10,
            "max_positions": 10,
        },
        "research_order": list(D24_VARIANTS),
        "trigger_audit": {
            key: dict(value) for key, value in trigger_audit.items()
        },
        "audit": dict(audit),
        "evidence_status": (
            "retrospective segmented portfolio backtest; all years were "
            "observed during candidate generation"
        ),
    }


def evaluate_d24_upgrade(
    candidate: Mapping[str, Any],
    d23_baseline: Mapping[str, Any],
    *,
    confirmation_valid: bool,
) -> dict[str, Any]:
    """Apply every frozen D24 full-period promotion gate."""

    gates = {
        "confirmation_selection_valid": bool(confirmation_valid),
        "annualized_return_ge_95pct_d23": (
            _finite(candidate, "annualized_return")
            >= 0.95 * _finite(d23_baseline, "annualized_return")
        ),
        "max_drawdown_le_d23": (
            _finite(candidate, "max_drawdown")
            <= _finite(d23_baseline, "max_drawdown")
        ),
        "sharpe_gt_d23": (
            _finite(candidate, "sharpe") > _finite(d23_baseline, "sharpe")
        ),
        "profit_factor_gt_d23": (
            _finite(candidate, "profit_factor")
            > _finite(d23_baseline, "profit_factor")
        ),
        "closed_episodes_ge_85pct_d23": (
            _finite(candidate, "closed_event_count")
            >= 0.85 * _finite(d23_baseline, "closed_event_count")
        ),
        "discovery_average_gt_zero": (
            _finite(candidate, "discovery_average_event_return") > 0
        ),
        "confirmation_average_gt_zero": (
            _finite(candidate, "confirmation_average_event_return") > 0
        ),
        "final_average_gt_zero": (
            _finite(candidate, "final_average_event_return") > 0
        ),
        "positive_years_2021_2026_ge_5": (
            _finite(candidate, "positive_years_2021_2026") >= 5
        ),
    }
    return {"passed": bool(all(gates.values())), "gates": gates}


def _discovery_eligible(
    candidate: Mapping[str, Any],
    baseline: Mapping[str, Any],
) -> bool:
    return bool(
        _finite(candidate, "discovery_stage1_fill_count") >= 1
        and _finite(candidate, "discovery_closed_event_count")
        >= 0.85 * _finite(baseline, "discovery_closed_event_count")
        and _finite(candidate, "discovery_average_event_return") > 0
        and _finite(candidate, "discovery_event_profit_factor") > 1.0
        and _finite(candidate, "discovery_portfolio_annualized_return")
        >= 0.95 * _finite(baseline, "discovery_portfolio_annualized_return")
        and _finite(candidate, "discovery_portfolio_max_drawdown")
        <= _finite(baseline, "discovery_portfolio_max_drawdown")
        and math.isfinite(_finite(candidate, "discovery_portfolio_sharpe"))
    )


def _confirmation_comparison(
    union: Mapping[str, Any],
    winner: Mapping[str, Any],
) -> dict[str, Any]:
    gates = {
        "annualized_return_gt_single": (
            _finite(union, "confirmation_portfolio_annualized_return")
            > _finite(winner, "confirmation_portfolio_annualized_return")
        ),
        "max_drawdown_lt_single": (
            _finite(union, "confirmation_portfolio_max_drawdown")
            < _finite(winner, "confirmation_portfolio_max_drawdown")
        ),
        "sharpe_gt_single": (
            _finite(union, "confirmation_portfolio_sharpe")
            > _finite(winner, "confirmation_portfolio_sharpe")
        ),
        "episode_profit_factor_gt_single": (
            _finite(union, "confirmation_event_profit_factor")
            > _finite(winner, "confirmation_event_profit_factor")
        ),
    }
    return {
        "evaluated": True,
        "union_strictly_better": bool(all(gates.values())),
        "gates": gates,
    }


def select_d24_candidate(
    rows: list[Mapping[str, Any]],
    d23_baseline: Mapping[str, Any],
) -> dict[str, Any]:
    """Select single-signal discovery winner, then test the union once."""

    candidate_ids = [str(row.get("candidate_id")) for row in rows]
    if (
        len(candidate_ids) != len(D24_VARIANTS)
        or len(set(candidate_ids)) != len(candidate_ids)
        or set(candidate_ids) != set(D24_VARIANTS)
    ):
        raise ValueError("rows must contain each frozen D24 candidates exactly once")
    by_id = {str(row["candidate_id"]): row for row in rows}
    baseline = by_id["d23_baseline"]
    eligible = [
        by_id[candidate_id]
        for candidate_id in _SINGLE_SIGNAL_VARIANTS
        if _discovery_eligible(by_id[candidate_id], baseline)
    ]
    if not eligible:
        unavailable = {
            "passed": False,
            "gates": {"discovery_candidate_available": False},
        }
        return {
            "discovery_candidate": None,
            "discovery_eligible": [],
            "selected_candidate": "d23_baseline",
            "confirmation": {
                "evaluated": False,
                "union_strictly_better": False,
                "gates": {},
            },
            "upgrade": unavailable,
            "official_strategy": D23_OFFICIAL_ID,
        }

    discovery_winner = sorted(
        eligible,
        key=lambda row: (
            -_finite(row, "discovery_portfolio_sharpe"),
            -_finite(row, "discovery_event_profit_factor"),
            -_finite(row, "discovery_portfolio_annualized_return"),
            _finite(row, "discovery_portfolio_max_drawdown"),
            str(row["candidate_id"]),
        ),
    )[0]
    confirmation = _confirmation_comparison(
        by_id["union_staged"],
        discovery_winner,
    )
    selected = (
        by_id["union_staged"]
        if confirmation["union_strictly_better"]
        else discovery_winner
    )
    upgrade = evaluate_d24_upgrade(
        selected,
        d23_baseline,
        confirmation_valid=bool(confirmation["evaluated"]),
    )
    selected_id = str(selected["candidate_id"])
    return {
        "discovery_candidate": str(discovery_winner["candidate_id"]),
        "discovery_eligible": sorted(str(row["candidate_id"]) for row in eligible),
        "selected_candidate": selected_id,
        "confirmation": confirmation,
        "upgrade": upgrade,
        "official_strategy": selected_id if upgrade["passed"] else D23_OFFICIAL_ID,
    }


def build_audit(
    rows: pd.DataFrame,
    baseline_reproduced: bool,
    decision: Mapping[str, Any],
    output_names: Collection[str],
) -> dict[str, Any]:
    """Build structural audit independently from economic promotion."""

    ids = rows.get("candidate_id", pd.Series(dtype=object)).astype(str)
    exact_candidates = bool(
        len(ids) == len(D24_VARIANTS)
        and not ids.duplicated().any()
        and set(ids) == set(D24_VARIANTS)
    )
    selected = str(decision.get("selected_candidate", ""))
    decision_present = bool(
        selected in D24_VARIANTS
        and isinstance(decision.get("upgrade"), Mapping)
        and "passed" in decision["upgrade"]
    )
    outputs_complete = _REQUIRED_OUTPUTS.issubset(set(output_names))
    return {
        "passed": bool(
            exact_candidates
            and baseline_reproduced
            and decision_present
            and outputs_complete
        ),
        "candidate_count": int(len(ids)),
        "exact_candidate_set": exact_candidates,
        "baseline_reproduced": bool(baseline_reproduced),
        "decision_present": decision_present,
        "outputs_complete": outputs_complete,
        "decisions": dict(decision),
    }


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _d24_warmup_start(repository: Any, spec: Any, start: date) -> date:
    """Reserve factor warmup plus 100 sessions for stable MACD initialization."""

    factor_start = _d21_warmup_start(repository, spec, start)
    prior_dates = repository.load_trade_dates(
        start - timedelta(days=730),
        start - timedelta(days=1),
    )
    if not prior_dates:
        return factor_start
    macd_start = prior_dates[-100] if len(prior_dates) >= 100 else prior_dates[0]
    return min(factor_start, macd_start)


def _write_candidate(
    directory: Path,
    result: Any,
    trades: list[dict[str, Any]],
    legs: list[dict[str, Any]],
    spec: Any,
    *,
    variant: str,
) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    result.equity_curve.reset_index().to_csv(directory / "equity.csv", index=False)
    pd.DataFrame(trades).to_csv(directory / "trades.csv", index=False)
    pd.DataFrame(legs, columns=_PARTIAL_EXIT_COLUMNS).to_csv(
        directory / "partial_exit_legs.csv",
        index=False,
    )
    (directory / "strategy.json").write_text(
        json.dumps(
            _candidate_strategy_payload(spec, variant),
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )


def _actual_trigger_audit(
    rules: StagedExhaustionExitRules,
    result: Any,
) -> dict[str, int]:
    audit = rules.audit
    stage1_reasons = {
        "macd_top_divergence_stage1",
        "volume_price_exhaustion_stage1",
    }
    stage2_reasons = {"ma5_macd_confirmation_stage2"}
    partial_reasons = stage1_reasons | stage2_reasons
    partial_orders = {
        order.order_id
        for order in result.orders
        if order.side == OrderSide.SELL and order.reason in partial_reasons
    }
    partial_fill_orders = {
        fill.order_id
        for fill in result.fills
        if fill.side == OrderSide.SELL and fill.reason in partial_reasons
    }
    audit.update(
        {
            "stage1_orders": sum(
                order.side == OrderSide.SELL and order.reason in stage1_reasons
                for order in result.orders
            ),
            "stage1_fills": len(
                {
                    fill.order_id
                    for fill in result.fills
                    if fill.side == OrderSide.SELL and fill.reason in stage1_reasons
                }
            ),
            "stage2_orders": sum(
                order.side == OrderSide.SELL and order.reason in stage2_reasons
                for order in result.orders
            ),
            "stage2_fills": len(
                {
                    fill.order_id
                    for fill in result.fills
                    if fill.side == OrderSide.SELL and fill.reason in stage2_reasons
                }
            ),
            "unfilled_partial_orders": len(partial_orders - partial_fill_orders),
        }
    )
    return audit


def run_study(
    *,
    output: Path,
    d23_manifest: Path,
    start: date = START_DATE,
    end: date = END_DATE,
    settings: QuantSettings | None = None,
) -> dict[str, object]:
    """Run the frozen D24 exit candidates on the unchanged D23 portfolio."""

    settings = settings or QuantSettings.from_env()
    d23 = json.loads(d23_manifest.read_text(encoding="utf-8"))
    d23_audit = d23.get("audit", {})
    d23_decisions = d23_audit.get("decisions", {})
    if (
        d23.get("status") != "complete"
        or not d23_audit.get("passed")
        or d23_decisions.get("official_strategy") != D23_OFFICIAL_ID
    ):
        raise ValueError(
            "D23 manifest must be complete, audited, and select "
            "recent_cohort_any_loss_cap5"
        )

    cache = Path(d23["inputs"]["candidate_cache"])
    cache_hash = _sha256(cache)
    if cache_hash != d23["inputs"]["candidate_cache_sha256"]:
        raise ValueError("D23 candidate cache hash mismatch")
    d23_comparison = pd.read_csv(d23_manifest.parent / "comparison.csv")
    expected_rows = d23_comparison.loc[
        d23_comparison.candidate_id.eq(D23_OFFICIAL_ID)
    ]
    if len(expected_rows) != 1:
        raise ValueError("D23 comparison must contain one official baseline")
    expected_d23 = expected_rows.iloc[0].to_dict()

    output.mkdir(parents=True, exist_ok=True)
    repository = QuantRepository(settings.db_path, read_only=True)
    try:
        master = strategy_for_d24_variant("d23_baseline")
        warmup = _d24_warmup_start(repository, master, start)
        factor_bars = repository.load_standard_bars(warmup, end)
        bars = factor_bars.loc[
            factor_bars.trade_date.ge(start), ENGINE_BAR_COLUMNS
        ].copy()
        from core.quant.strategy.evaluator import build_signal_frame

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
        rank_state = build_rank_state(factor_bars, entry_keys)
        ranked = apply_ranking_variant(market_gated, rank_state, "ma_depth_20")
        frame = _strategy_frame(signal_frame, ranked)
        exit_frame = prepare_staged_exit_frame(factor_bars)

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
        partial_rows: list[dict[str, Any]] = []
        trigger_audit: dict[str, dict[str, int]] = {}

        for variant in D24_VARIANTS:
            print(
                json.dumps({"stage": "candidate", "candidate_id": variant}),
                flush=True,
            )
            spec = strategy_for_d24_variant(variant)
            rules = StagedExhaustionExitRules(variant, exit_frame)
            raw_executor = _SignalExecutor(spec, frame, rules, costs)
            regime_executor: Callable[[date, Any, Any], list[OrderRequest]] = (
                RegimePositionCap(raw_executor, strong_only_dates)
            )
            cohort_wrapper = RecentCohortPositionCap(
                regime_executor,
                rule="any_loss",
            )

            _reset_order_counter()
            signal_count = count_entry_signals(spec, frame, start)
            result = BacktestEngine(
                bars,
                1_000_000.0,
                costs,
                valuation_field="close",
                corporate_actions=actions,
            ).run(cohort_wrapper)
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
                metrics.update(
                    {
                        f"{segment}_{name}": value
                        for name, value in _segment_metrics(
                            trades,
                            segment_start,
                            segment_end,
                        ).items()
                    }
                )
                metrics.update(
                    {
                        f"{segment}_{name}": value
                        for name, value in portfolio_segment_metrics(
                            result.equity_curve,
                            segment_start,
                            segment_end,
                        ).items()
                    }
                )
            oos = _segment_metrics(trades, date(2021, 1, 1), date(2026, 12, 31))
            metrics.update({f"oos_{name}": value for name, value in oos.items()})
            yearly = yearly_event_rows(variant, trades)
            metrics["positive_years_2021_2026"] = sum(
                int(row["year"]) >= 2021 and float(row["average_return"]) > 0
                for row in yearly
            )
            audit_row = _actual_trigger_audit(rules, result)
            risk_audit = cohort_wrapper.audit
            trigger_audit[variant] = audit_row
            yearly_rows.extend(yearly)
            reasons = Counter(
                fill.reason or "unknown"
                for fill in result.fills
                if fill.side == OrderSide.SELL
            )
            exit_rows.extend(
                {
                    "candidate_id": variant,
                    "reason": reason,
                    "count": count,
                }
                for reason, count in reasons.items()
            )
            legs = partial_exit_leg_rows(
                variant,
                result.fills,
                result.orders,
                result.corporate_actions,
            )
            stage1_legs = [
                leg
                for leg in legs
                if str(leg["reason"]).endswith("stage1")
                and leg.get("signal_date")
            ]
            for segment, (segment_start, segment_end) in SEGMENTS.items():
                metrics[f"{segment}_stage1_fill_count"] = sum(
                    segment_start
                    <= date.fromisoformat(str(leg["signal_date"]))
                    <= segment_end
                    for leg in stage1_legs
                )
            comparison_rows.append(
                {
                    "candidate_id": variant,
                    **risk_audit,
                    **audit_row,
                    **metrics,
                }
            )
            partial_rows.extend(legs)
            _write_candidate(
                output / "candidates" / variant,
                result,
                trades,
                legs,
                spec,
                variant=variant,
            )

        comparison = pd.DataFrame(comparison_rows)
        comparison["candidate_order"] = comparison.candidate_id.map(
            {name: index for index, name in enumerate(D24_VARIANTS)}
        )
        comparison = comparison.sort_values("candidate_order").drop(
            columns="candidate_order"
        )
        reproduced = comparison.loc[
            comparison.candidate_id.eq("d23_baseline")
        ].iloc[0].to_dict()
        baseline_reproduced, parity = _baseline_parity(reproduced, expected_d23)
        decisions = select_d24_candidate(
            comparison.to_dict(orient="records"),
            expected_d23,
        )
        audit = build_audit(
            comparison,
            baseline_reproduced,
            decisions,
            _REQUIRED_OUTPUTS,
        )
        audit["baseline_parity"] = parity
        audit["sequential_design"] = True
        if not audit["passed"]:
            decisions["official_strategy"] = D23_OFFICIAL_ID
            decisions["promotion_blocked_by_audit"] = True
            audit["decisions"] = dict(decisions)

        pd.DataFrame(yearly_rows).to_csv(output / "yearly.csv", index=False)
        pd.DataFrame(exit_rows).to_csv(output / "exit_reasons.csv", index=False)
        pd.DataFrame(partial_rows, columns=_PARTIAL_EXIT_COLUMNS).to_csv(
            output / "partial_exit_legs.csv",
            index=False,
        )
        comparison.to_csv(output / "comparison.csv", index=False)
        pd.DataFrame(
            [
                {"candidate_id": candidate_id, **values}
                for candidate_id, values in trigger_audit.items()
            ]
        ).to_csv(output / "trigger_audit.csv", index=False)
        (output / "stage_decisions.json").write_text(
            json.dumps(_json_safe(decisions), ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        (output / "audit.json").write_text(
            json.dumps(_json_safe(audit), ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        code_hashes = _runtime_code_hashes()
        for filename in (
            "strategy_one_d19.py",
            "strategy_one_d21.py",
            "strategy_one_d23.py",
            "strategy_one_d24.py",
        ):
            code_hashes[f"research/{filename}"] = _sha256(
                Path(__file__).with_name(filename)
            )
        code_hashes["strategy/staged_exhaustion_exit.py"] = _sha256(
            Path(__file__).parents[1] / "strategy" / "staged_exhaustion_exit.py"
        )
        manifest = _manifest_payload(
            start=start,
            end=end,
            database=settings.db_path,
            database_version=repository.data_version(),
            d23_manifest=d23_manifest,
            d23_manifest_sha256=_sha256(d23_manifest),
            candidate_cache=cache,
            candidate_cache_sha256=cache_hash,
            runtime_code_files=code_hashes,
            trigger_audit=trigger_audit,
            audit=audit,
        )
        (output / "manifest.json").write_text(
            json.dumps(_json_safe(manifest), ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        return {
            "comparison": comparison,
            "yearly": pd.DataFrame(yearly_rows),
            "partial_exit_legs": pd.DataFrame(
                partial_rows,
                columns=_PARTIAL_EXIT_COLUMNS,
            ),
            "trigger_audit": trigger_audit,
            "audit": audit,
            "decisions": decisions,
        }
    finally:
        repository.close()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--d23-manifest", required=True, type=Path)
    parser.add_argument("--start", type=date.fromisoformat, default=START_DATE)
    parser.add_argument("--end", type=date.fromisoformat, default=END_DATE)
    args = parser.parse_args()
    run_study(
        output=args.output,
        d23_manifest=args.d23_manifest,
        start=args.start,
        end=args.end,
        settings=QuantSettings(db_path=args.db, runs_path=args.output / "runs"),
    )


if __name__ == "__main__":
    main()
