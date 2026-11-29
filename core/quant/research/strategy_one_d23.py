"""D23 Strategy One research: recent-cohort health risk overlay."""

from __future__ import annotations

import argparse
from collections import Counter
from collections import deque
from collections.abc import Callable, Collection, Mapping
from dataclasses import dataclass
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
from core.quant.engine.corporate_actions import CorporateActionBook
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
    FIXED_EXIT_PARAMS,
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
from core.quant.research.strategy_one_optimization import (
    SEGMENTS,
    _StrategyOneExitRules,
    _segment_metrics,
)
from core.quant.service import _SignalExecutor, _reset_order_counter


D23_VARIANTS = (
    "ma_depth_20_baseline",
    "recent_cohort_any_loss_cap5",
    "recent_cohort_broad_deep_cap5",
)
D23_RISK_CAP = 5
D19_OFFICIAL_ID = "union_low_mid_5slot__fixed20_stop7"
STUDY_VERSION = "strategy-one-optimization.d23.v1"
D23_RULES: dict[str, str | None] = {
    "ma_depth_20_baseline": None,
    "recent_cohort_any_loss_cap5": "any_loss",
    "recent_cohort_broad_deep_cap5": "broad_deep",
}


def strategy_for_d23_variant(variant: str):
    """Return the unchanged D21 ma-depth strategy for one D23 overlay."""
    if variant not in D23_VARIANTS:
        raise ValueError(f"unknown D23 variant: {variant}")
    from core.quant.research.strategy_one_d21 import strategy_for_variant

    return strategy_for_variant("ma_depth_20")


def _candidate_strategy_payload(spec: Any, variant: str) -> dict[str, Any]:
    if variant not in D23_VARIANTS:
        raise ValueError(f"unknown D23 variant: {variant}")
    from core.quant.research.strategy_one_d21 import (
        _candidate_strategy_payload as d21_strategy_payload,
    )

    payload = d21_strategy_payload(spec, "ma_depth_20")
    payload.update({
        "d23_variant": variant,
        "d23_recent_cohort_rule": D23_RULES[variant],
        "d23_risk_cap": D23_RISK_CAP,
        "d23_recent_window_sessions": 10,
    })
    return payload


def _manifest_payload(
    *,
    start: date,
    end: date,
    database: Path,
    database_version: str,
    d21_manifest: Path,
    d21_manifest_sha256: str,
    candidate_cache: Path,
    candidate_cache_sha256: str,
    runtime_code_files: Mapping[str, str],
    risk_audit: Mapping[str, Mapping[str, int]],
    audit: Mapping[str, Any],
) -> dict[str, Any]:
    return {
        "version": STUDY_VERSION,
        "status": "complete",
        "period": {"start": start.isoformat(), "end": end.isoformat()},
        "inputs": {
            "database": str(database.resolve()),
            "database_version": database_version,
            "d21_manifest": str(d21_manifest.resolve()),
            "d21_manifest_sha256": d21_manifest_sha256,
            "candidate_cache": str(candidate_cache.resolve()),
            "candidate_cache_sha256": candidate_cache_sha256,
            "runtime_code_files": dict(runtime_code_files),
        },
        "frozen_parameters": {
            "ranking_variant": "ma_depth_20",
            "recent_cohort_rules": dict(D23_RULES),
            "recent_window_sessions": 10,
            "risk_cap": D23_RISK_CAP,
            "minimum_valued_recent_positions": 3,
            "any_loss_threshold": 0.0,
            "broad_deep_return_threshold": -0.02,
            "broad_deep_below_cost_ratio": 2.0 / 3.0,
            "discovery_min_baseline_trade_fraction": 0.85,
            "confirmation_min_baseline_trade_fraction": 0.85,
            "target_weight": 0.10,
            "max_positions": 10,
        },
        "research_order": list(D23_VARIANTS),
        "risk_audit": {key: dict(value) for key, value in risk_audit.items()},
        "audit": dict(audit),
        "evidence_status": (
            "retrospective segmented portfolio backtest; all years were "
            "observed during candidate generation"
        ),
    }


@dataclass(frozen=True)
class RecentCohortState:
    valued_count: int
    aggregate_return: float | None
    below_cost_ratio: float | None


def recent_cohort_state(
    portfolio: Any,
    market: Any,
    trade_date: date,
    recent_dates: Collection[date],
) -> RecentCohortState:
    """Measure only valued positions bought during the supplied sessions."""
    dates = set(recent_dates)
    prices = market.close_prices(trade_date, "close")
    valued_count = 0
    market_value = 0.0
    cost_amount = 0.0
    below_cost_count = 0
    for ts_code, position in portfolio.positions.items():
        shares = int(position.total_shares)
        cost = float(position.cost_amount)
        if position.last_buy_date not in dates:
            continue
        try:
            price = float(prices[ts_code])
        except (KeyError, TypeError, ValueError):
            continue
        if shares <= 0 or cost <= 0 or not math.isfinite(price) or price <= 0:
            continue
        valued_count += 1
        market_value += price * shares
        cost_amount += cost
        below_cost_count += int(price < float(position.average_cost))
    if valued_count == 0 or cost_amount <= 0:
        return RecentCohortState(0, None, None)
    return RecentCohortState(
        valued_count=valued_count,
        aggregate_return=market_value / cost_amount - 1.0,
        below_cost_ratio=below_cost_count / valued_count,
    )


class RecentCohortPositionCap:
    """Reduce buy capacity when positions opened recently deteriorate together."""

    _VALID_RULES = {"any_loss", "broad_deep"}

    def __init__(
        self,
        executor: Callable[[date, Any, Any], list[OrderRequest]],
        *,
        rule: str,
        risk_cap: int = D23_RISK_CAP,
        window: int = 10,
    ) -> None:
        if rule not in self._VALID_RULES:
            raise ValueError(f"unknown recent-cohort rule: {rule}")
        if risk_cap <= 0:
            raise ValueError("risk_cap must be positive")
        if window <= 0:
            raise ValueError("window must be positive")
        self._executor = executor
        self._rule = rule
        self._risk_cap = int(risk_cap)
        self._recent_dates: deque[date] = deque(maxlen=int(window))
        self._audit = {
            "risk_active_days": 0,
            "suppressed_buy_orders": 0,
        }

    @property
    def audit(self) -> dict[str, int]:
        return dict(self._audit)

    def _risk_active(self, state: RecentCohortState) -> bool:
        if state.valued_count < 3 or state.aggregate_return is None:
            return False
        if self._rule == "any_loss":
            return state.aggregate_return < 0.0
        return bool(
            (
                state.aggregate_return < -0.02
                or math.isclose(state.aggregate_return, -0.02, abs_tol=1e-12)
            )
            and state.below_cost_ratio is not None
            and state.below_cost_ratio >= 2.0 / 3.0
        )

    def __call__(
        self,
        trade_date: date,
        portfolio: Any,
        market: Any,
    ) -> list[OrderRequest]:
        orders = self._executor(trade_date, portfolio, market)
        self._recent_dates.append(trade_date)
        state = recent_cohort_state(
            portfolio,
            market,
            trade_date,
            self._recent_dates,
        )
        if not self._risk_active(state):
            return orders

        self._audit["risk_active_days"] += 1
        held = sum(
            position.total_shares > 0
            for position in portfolio.positions.values()
        )
        capacity = max(self._risk_cap - held, 0)
        accepted: list[OrderRequest] = []
        suppressed = 0
        for order in orders:
            if order.side != OrderSide.BUY:
                accepted.append(order)
            elif capacity > 0:
                accepted.append(order)
                capacity -= 1
            else:
                suppressed += 1
        self._audit["suppressed_buy_orders"] += suppressed
        return accepted


def _finite(row: Mapping[str, Any], field: str) -> float:
    try:
        value = float(row[field])
    except (KeyError, TypeError, ValueError):
        return float("nan")
    return value if math.isfinite(value) else float("nan")


def evaluate_confirmation(
    candidate: Mapping[str, Any],
    baseline: Mapping[str, Any],
) -> dict[str, Any]:
    """Validate the discovery winner without changing its identity."""
    gates = {
        "drawdown_lt_d21_confirmation": (
            _finite(candidate, "confirmation_portfolio_max_drawdown")
            < _finite(baseline, "confirmation_portfolio_max_drawdown")
        ),
        "sharpe_gt_d21_confirmation": (
            _finite(candidate, "confirmation_portfolio_sharpe")
            > _finite(baseline, "confirmation_portfolio_sharpe")
        ),
        "closed_trades_ge_85pct_d21_confirmation": (
            _finite(candidate, "confirmation_closed_event_count")
            >= 0.85 * _finite(baseline, "confirmation_closed_event_count")
        ),
        "average_event_return_gt_zero": (
            _finite(candidate, "confirmation_average_event_return") > 0
        ),
    }
    return {"passed": bool(all(gates.values())), "gates": gates}


def evaluate_d23_upgrade(
    candidate: Mapping[str, Any],
    d19_baseline: Mapping[str, Any],
    confirmation: Mapping[str, Any],
) -> dict[str, Any]:
    """Apply every frozen D23 final promotion gate."""
    gates = {
        "confirmation_passed": bool(confirmation.get("passed", False)),
        "annualized_return_gt_d19": (
            _finite(candidate, "annualized_return")
            > _finite(d19_baseline, "annualized_return")
        ),
        "max_drawdown_lt_d19": (
            _finite(candidate, "max_drawdown")
            < _finite(d19_baseline, "max_drawdown")
        ),
        "sharpe_gt_d19": (
            _finite(candidate, "sharpe") > _finite(d19_baseline, "sharpe")
        ),
        "profit_factor_gt_d19": (
            _finite(candidate, "profit_factor")
            > _finite(d19_baseline, "profit_factor")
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
        "final_average_gt_zero": (
            _finite(candidate, "final_average_event_return") > 0
        ),
    }
    return {"passed": bool(all(gates.values())), "gates": gates}


def select_d23_candidate(
    rows: list[Mapping[str, Any]],
    d19_baseline: Mapping[str, Any],
) -> dict[str, Any]:
    """Choose one recent-cohort rule in discovery, then validate it once."""
    candidate_ids = [str(row.get("candidate_id")) for row in rows]
    if (
        len(candidate_ids) != len(D23_VARIANTS)
        or len(set(candidate_ids)) != len(candidate_ids)
        or set(candidate_ids) != set(D23_VARIANTS)
    ):
        raise ValueError("rows must contain each frozen D23 candidates exactly once")
    by_id = {str(row["candidate_id"]): row for row in rows}
    baseline = by_id["ma_depth_20_baseline"]
    minimum_count = 0.85 * _finite(baseline, "discovery_closed_event_count")
    eligible = [
        by_id[candidate_id]
        for candidate_id in D23_VARIANTS[1:]
        if _finite(by_id[candidate_id], "discovery_closed_event_count")
        >= minimum_count
        and _finite(by_id[candidate_id], "discovery_average_event_return") > 0
        and _finite(by_id[candidate_id], "discovery_event_profit_factor") > 1.0
        and _finite(by_id[candidate_id], "discovery_portfolio_max_drawdown")
        < _finite(baseline, "discovery_portfolio_max_drawdown")
        and math.isfinite(
            _finite(by_id[candidate_id], "discovery_portfolio_sharpe")
        )
    ]
    if not eligible:
        unavailable = {
            "passed": False,
            "gates": {"discovery_candidate_available": False},
        }
        return {
            "discovery_candidate": None,
            "discovery_eligible": [],
            "selected_candidate": "ma_depth_20_baseline",
            "confirmation": unavailable,
            "upgrade": unavailable,
            "official_strategy": D19_OFFICIAL_ID,
        }

    winner = sorted(
        eligible,
        key=lambda row: (
            -_finite(row, "discovery_portfolio_sharpe"),
            -_finite(row, "discovery_portfolio_annualized_return"),
            _finite(row, "discovery_portfolio_max_drawdown"),
            str(row["candidate_id"]),
        ),
    )[0]
    selected_id = str(winner["candidate_id"])
    confirmation = evaluate_confirmation(winner, baseline)
    upgrade = evaluate_d23_upgrade(winner, d19_baseline, confirmation)
    return {
        "discovery_candidate": selected_id,
        "discovery_eligible": [str(row["candidate_id"]) for row in eligible],
        "selected_candidate": selected_id,
        "confirmation": confirmation,
        "upgrade": upgrade,
        "official_strategy": selected_id if upgrade["passed"] else D19_OFFICIAL_ID,
    }


def build_audit(
    rows: pd.DataFrame,
    baseline_reproduced: bool,
    decision: Mapping[str, Any],
) -> dict[str, Any]:
    """Build structural D23 audit independently from economic promotion."""
    candidate_ids = rows.get("candidate_id", pd.Series(dtype=object)).astype(str)
    exact_candidates = bool(
        len(candidate_ids) == len(D23_VARIANTS)
        and not candidate_ids.duplicated().any()
        and set(candidate_ids) == set(D23_VARIANTS)
    )
    selected = str(decision.get("selected_candidate", ""))
    decision_present = bool(
        selected in D23_VARIANTS
        and isinstance(decision.get("upgrade"), Mapping)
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
    (directory / "strategy.json").write_text(
        json.dumps(
            _candidate_strategy_payload(spec, variant),
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )


def run_study(
    *,
    output: Path,
    d21_manifest: Path,
    start: date = START_DATE,
    end: date = END_DATE,
    settings: QuantSettings | None = None,
) -> dict[str, object]:
    """Run all frozen D23 candidates and audit the sequential decision."""
    settings = settings or QuantSettings.from_env()
    d21 = json.loads(d21_manifest.read_text(encoding="utf-8"))
    d21_audit = d21.get("audit", {})
    d21_decisions = d21_audit.get("decisions", {})
    if (
        d21.get("status") != "complete"
        or not d21_audit.get("passed")
        or d21_decisions.get("selected_candidate") != "ma_depth_20"
    ):
        raise ValueError(
            "D21 manifest must be complete, audited, and select ma_depth_20"
        )

    cache = Path(d21["inputs"]["candidate_cache"])
    cache_hash = _sha256(cache)
    if cache_hash != d21["inputs"]["candidate_cache_sha256"]:
        raise ValueError("D21 candidate cache hash mismatch")
    d21_comparison = pd.read_csv(d21_manifest.parent / "comparison.csv")
    d21_rows = d21_comparison.loc[
        d21_comparison.candidate_id.eq("ma_depth_20")
    ]
    d19_rows = d21_comparison.loc[
        d21_comparison.candidate_id.eq("d19_baseline")
    ]
    if len(d21_rows) != 1 or len(d19_rows) != 1:
        raise ValueError("D21 comparison must contain unique D21 and D19 baselines")
    expected_d21 = d21_rows.iloc[0].to_dict()
    expected_d19 = d19_rows.iloc[0].to_dict()

    output.mkdir(parents=True, exist_ok=True)
    repository = QuantRepository(settings.db_path, read_only=True)
    try:
        master = strategy_for_d23_variant("ma_depth_20_baseline")
        warmup = _d21_warmup_start(repository, master, start)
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
        risk_audit: dict[str, dict[str, int]] = {}

        for variant in D23_VARIANTS:
            print(
                json.dumps({"stage": "candidate", "candidate_id": variant}),
                flush=True,
            )
            spec = strategy_for_d23_variant(variant)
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
            rule = D23_RULES[variant]
            wrapper: RecentCohortPositionCap | None = None
            if rule is not None:
                wrapper = RecentCohortPositionCap(executor, rule=rule)
                executor = wrapper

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
                metrics.update({
                    f"{segment}_{name}": value
                    for name, value in _segment_metrics(
                        trades, segment_start, segment_end
                    ).items()
                })
                metrics.update({
                    f"{segment}_{name}": value
                    for name, value in portfolio_segment_metrics(
                        result.equity_curve, segment_start, segment_end
                    ).items()
                })
            oos = _segment_metrics(trades, date(2021, 1, 1), date(2026, 12, 31))
            metrics.update({f"oos_{name}": value for name, value in oos.items()})
            yearly = yearly_event_rows(variant, trades)
            metrics["positive_years_2021_2026"] = sum(
                int(row["year"]) >= 2021 and float(row["average_return"]) > 0
                for row in yearly
            )
            variant_audit = (
                wrapper.audit
                if wrapper is not None
                else {"risk_active_days": 0, "suppressed_buy_orders": 0}
            )
            risk_audit[variant] = variant_audit
            comparison_rows.append({
                "candidate_id": variant,
                "recent_cohort_rule": rule,
                **variant_audit,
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
            {name: index for index, name in enumerate(D23_VARIANTS)}
        )
        comparison = comparison.sort_values("candidate_order").drop(
            columns="candidate_order"
        )
        reproduced = comparison.loc[
            comparison.candidate_id.eq("ma_depth_20_baseline")
        ].iloc[0].to_dict()
        baseline_reproduced, parity = _baseline_parity(reproduced, expected_d21)
        decisions = select_d23_candidate(
            comparison.to_dict(orient="records"),
            expected_d19,
        )
        audit = build_audit(comparison, baseline_reproduced, decisions)
        audit["baseline_parity"] = parity
        audit["sequential_design"] = True
        if not audit["passed"]:
            decisions["official_strategy"] = D19_OFFICIAL_ID
            decisions["promotion_blocked_by_audit"] = True
            audit["decisions"] = dict(decisions)

        pd.DataFrame(yearly_rows).to_csv(output / "yearly.csv", index=False)
        pd.DataFrame(exit_rows).to_csv(output / "exit_reasons.csv", index=False)
        comparison.to_csv(output / "comparison.csv", index=False)
        pd.DataFrame([
            {"candidate_id": key, **value}
            for key, value in risk_audit.items()
        ]).to_csv(output / "risk_audit.csv", index=False)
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
        ):
            code_hashes[f"research/{filename}"] = _sha256(
                Path(__file__).with_name(filename)
            )
        manifest = _manifest_payload(
            start=start,
            end=end,
            database=settings.db_path,
            database_version=repository.data_version(),
            d21_manifest=d21_manifest,
            d21_manifest_sha256=_sha256(d21_manifest),
            candidate_cache=cache,
            candidate_cache_sha256=cache_hash,
            runtime_code_files=code_hashes,
            risk_audit=risk_audit,
            audit=audit,
        )
        (output / "manifest.json").write_text(
            json.dumps(_json_safe(manifest), ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        return {
            "comparison": comparison,
            "yearly": pd.DataFrame(yearly_rows),
            "risk_audit": risk_audit,
            "audit": audit,
            "decisions": decisions,
        }
    finally:
        repository.close()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--d21-manifest", required=True, type=Path)
    parser.add_argument("--start", type=date.fromisoformat, default=START_DATE)
    parser.add_argument("--end", type=date.fromisoformat, default=END_DATE)
    args = parser.parse_args()
    run_study(
        output=args.output,
        d21_manifest=args.d21_manifest,
        start=args.start,
        end=args.end,
        settings=QuantSettings(db_path=args.db, runs_path=args.output / "runs"),
    )


if __name__ == "__main__":
    main()
