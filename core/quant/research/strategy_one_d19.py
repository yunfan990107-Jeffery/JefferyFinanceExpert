"""D19 Strategy One optimization: market opportunity expansion and pure 3221.

The study is intentionally sequential.  It first compares four frozen market
regimes with the D17 exit, then applies isolated 3221 partial-profit variants
only to the selected market regime.  No threshold is fitted inside this run.
"""
from __future__ import annotations

import argparse
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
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
    FACTOR_REF,
    HIT_COLUMN,
    SCORE_COLUMN,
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
from core.quant.research.strategy_one_optimization import (
    SEGMENTS,
    _StrategyOneExitRules,
    _segment_metrics,
)
from core.quant.service import _SignalExecutor, _factor_warmup_start, _reset_order_counter
from core.quant.strategy.evaluator import build_signal_frame
from core.quant.strategy.zg_exit import ExitAction


ADVANCER_Q80 = 0.7256424184445597
MA60_Q40 = 0.3113486779233738
MA60_Q60 = 0.45240184963500213
MARKET_VARIANTS = (
    "d17_baseline",
    "union_low",
    "union_low_mid_5slot",
    "union_low_mid_10slot",
)
EXIT_VARIANTS = (
    "fixed20_stop7",
    "pure3221_stage1",
    "pure3221_stage2",
    "pure3221_full",
)
STUDY_VERSION = "strategy-one-optimization.d19.v1"
FIXED_EXIT_PARAMS: dict[str, float | int] = {
    "ma20_break_days": 10_000,
    "stop_loss_pct": 0.07,
    "trailing_activate_pct": 1_000.0,
    "trailing_drawdown_pct": 1.0,
    "max_holding_days": 20,
}


def _finite(row: Mapping[str, Any], field: str) -> float:
    try:
        value = float(row[field])
    except (KeyError, TypeError, ValueError):
        return float("nan")
    return value if math.isfinite(value) else float("nan")


def apply_market_variant(frame: pd.DataFrame, variant: str) -> pd.DataFrame:
    """Apply a frozen market regime to raw double-five cash-value candidates."""
    if variant not in MARKET_VARIANTS:
        raise ValueError(f"unknown market variant: {variant}")
    required = {
        "raw_hit",
        "cash_hit",
        "breadth_rebound_hit",
        "technical_score",
        "advancer_ratio",
        "above_ma60_ratio",
    }
    missing = required.difference(frame.columns)
    if missing:
        raise ValueError(f"missing market variant columns: {sorted(missing)}")

    result = frame.copy()
    raw_cash = (
        result.raw_hit.fillna(False).astype(bool)
        & result.cash_hit.fillna(False).astype(bool)
    )
    d17_day = result.breadth_rebound_hit.fillna(False).astype(bool)
    advancers = pd.to_numeric(result.advancer_ratio, errors="coerce")
    ma60 = pd.to_numeric(result.above_ma60_ratio, errors="coerce")
    strong_low = advancers.ge(ADVANCER_Q80) & ma60.le(MA60_Q40)
    strong_low_mid = advancers.ge(ADVANCER_Q80) & ma60.le(MA60_Q60)
    if variant == "d17_baseline":
        market_day = d17_day
    elif variant == "union_low":
        market_day = d17_day | strong_low
    else:
        market_day = d17_day | strong_low_mid

    result["d17_market_day"] = d17_day.astype(bool)
    result["strong_only_day"] = (market_day & ~d17_day).astype(bool)
    result["entry_hit"] = (raw_cash & market_day).fillna(False).astype(bool)
    result["rank_score"] = pd.to_numeric(result.technical_score, errors="coerce")
    return result


class RegimePositionCap:
    """Limit total positions on strong-expansion-only signal dates."""

    def __init__(
        self,
        executor: Callable[[date, Any, Any], list[OrderRequest]],
        strong_only_dates: set[date],
        *,
        strong_only_cap: int = 5,
    ) -> None:
        if strong_only_cap <= 0:
            raise ValueError("strong_only_cap must be positive")
        self._executor = executor
        self._strong_only_dates = set(strong_only_dates)
        self._cap = strong_only_cap

    def __call__(self, trade_date: date, portfolio: Any, market: Any) -> list[OrderRequest]:
        orders = self._executor(trade_date, portfolio, market)
        if trade_date not in self._strong_only_dates:
            return orders
        held = sum(
            position.total_shares > 0
            for position in portfolio.positions.values()
        )
        capacity = max(self._cap - held, 0)
        accepted: list[OrderRequest] = []
        for order in orders:
            if order.side != OrderSide.BUY:
                accepted.append(order)
            elif capacity > 0:
                accepted.append(order)
                capacity -= 1
        return accepted


class Pure3221ExitRules(_StrategyOneExitRules):
    """7% stop + isolated 3221 partial profits + day-20 timeout."""

    _TARGETS = (0.20, 0.35, 0.51875)
    _CUMULATIVE_SOLD = (0.30, 0.50, 0.70)

    def __init__(self, *args: Any, stage_count: int, **kwargs: Any) -> None:
        if stage_count not in {0, 1, 2, 3}:
            raise ValueError("stage_count must be between zero and three")
        super().__init__(*args, **kwargs)
        self._stage_count = stage_count
        self._position_state: dict[str, tuple[date | None, int]] = {}

    @classmethod
    def for_test(cls, bars: pd.DataFrame, *, stage_count: int) -> "Pure3221ExitRules":
        """Build the rule with only the state needed by unit tests."""
        instance = cls.__new__(cls)
        instance._bars_by_code = {
            str(code): part.sort_values("trade_date").reset_index(drop=True)
            for code, part in bars.groupby("ts_code", sort=False)
        }
        instance._stage_count = stage_count
        instance._position_state = {}
        return instance

    def should_exit(
        self,
        ts_code: str,
        trade_date: date,
        position: Any,
        bar: pd.Series,
    ) -> ExitAction | None:
        entry_date = position.last_buy_date
        state_entry, completed_stage = self._position_state.get(ts_code, (None, 0))
        if state_entry != entry_date:
            completed_stage = 0
            self._position_state[ts_code] = (entry_date, 0)

        close = float(bar["close"])
        average_cost = float(position.average_cost)
        if bool(bar.get("is_st_approx", False)):
            return ExitAction("st_approx")
        if average_cost > 0 and close <= average_cost * 0.93:
            return ExitAction("stop_loss")
        if self._holding_days(ts_code, trade_date, position) >= 20:
            return ExitAction("max_holding")
        if average_cost <= 0 or self._stage_count == 0:
            return None

        gain = close / average_cost - 1.0
        reached = min(
            sum(gain + 1e-12 >= target for target in self._TARGETS),
            self._stage_count,
        )
        if reached <= completed_stage:
            return None
        previous_sold = 0.0 if completed_stage == 0 else self._CUMULATIVE_SOLD[completed_stage - 1]
        target_sold = self._CUMULATIVE_SOLD[reached - 1]
        fraction = (target_sold - previous_sold) / (1.0 - previous_sold)
        self._position_state[ts_code] = (entry_date, reached)
        return ExitAction(f"pure_3221_stage_{reached}", fraction)


def evaluate_d19_upgrade(
    candidate: Mapping[str, Any],
    d17_baseline: Mapping[str, Any],
) -> dict[str, Any]:
    """Apply the preregistered absolute promotion gates."""
    sharpe = _finite(candidate, "sharpe")
    baseline_sharpe = _finite(d17_baseline, "sharpe")
    gates = {
        "annualized_return_ge_10pct": _finite(candidate, "annualized_return") >= 0.10,
        "max_drawdown_le_25pct": _finite(candidate, "max_drawdown") <= 0.25,
        "sharpe_ge_0_65": sharpe >= 0.65,
        "sharpe_ge_d17_plus_0_03_preferred": sharpe >= baseline_sharpe + 0.03,
        "portfolio_profit_factor_ge_1_50": _finite(candidate, "profit_factor") >= 1.50,
        "positive_years_2021_2026_ge_5": _finite(candidate, "positive_years_2021_2026") >= 5,
        "minimum_oos_trades_100": _finite(candidate, "oos_closed_event_count") >= 100,
    }
    # The relative Sharpe test was stated as preferred, not mandatory.
    mandatory = {key: value for key, value in gates.items() if not key.endswith("_preferred")}
    return {"passed": bool(all(mandatory.values())), "gates": gates}


def _selection_winner(rows: Sequence[Mapping[str, Any]]) -> Mapping[str, Any]:
    """Choose by 2021-24 portfolio CAGR without using the final audit segment."""
    eligible = [
        row for row in rows
        if _finite(row, "discovery_average_event_return") > 0
        and _finite(row, "confirmation_average_event_return") > 0
        and _finite(row, "confirmation_portfolio_max_drawdown") <= 0.25
        and _finite(row, "confirmation_event_profit_factor") >= 1.10
        and _finite(row, "confirmation_closed_event_count") >= 100
    ]
    pool = eligible or list(rows)
    return sorted(
        pool,
        key=lambda row: (
            -_finite(row, "confirmation_portfolio_annualized_return"),
            -_finite(row, "confirmation_average_event_return"),
            -_finite(row, "confirmation_event_profit_factor"),
            str(row["candidate_id"]),
        ),
    )[0]


def _portfolio_segment_metrics(
    equity_curve: pd.DataFrame,
    segment_start: date,
    segment_end: date,
) -> dict[str, float]:
    frame = equity_curve.copy()
    dates = pd.to_datetime(frame["trade_date"])
    selected = frame.loc[
        dates.dt.date.between(segment_start, segment_end), ["trade_date", "equity"]
    ].copy()
    if len(selected) < 2:
        return {"portfolio_annualized_return": float("nan"), "portfolio_max_drawdown": float("nan")}
    selected["trade_date"] = pd.to_datetime(selected.trade_date)
    equity = pd.to_numeric(selected.equity, errors="coerce").dropna()
    elapsed_years = (
        selected.trade_date.iloc[-1] - selected.trade_date.iloc[0]
    ).days / 365.25
    annualized = (
        (float(equity.iloc[-1]) / float(equity.iloc[0])) ** (1.0 / elapsed_years) - 1.0
        if elapsed_years > 0 and float(equity.iloc[0]) > 0
        else float("nan")
    )
    drawdown = 1.0 - equity / equity.cummax()
    return {
        "portfolio_annualized_return": annualized,
        "portfolio_max_drawdown": float(drawdown.max()),
    }


def _final_winner(
    rows: Sequence[Mapping[str, Any]],
    baseline: Mapping[str, Any],
) -> tuple[Mapping[str, Any], dict[str, Any]]:
    evaluated = [(row, evaluate_d19_upgrade(row, baseline)) for row in rows]
    passed = [pair for pair in evaluated if pair[1]["passed"]]
    pool = passed or evaluated
    chosen = sorted(
        pool,
        key=lambda pair: (
            -_finite(pair[0], "annualized_return"),
            -_finite(pair[0], "sharpe"),
            str(pair[0]["candidate_id"]),
        ),
    )[0]
    return chosen


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _prepare_candidates(
    candidates: pd.DataFrame,
    market: pd.DataFrame,
) -> pd.DataFrame:
    result = candidates.copy()
    result["trade_date"] = pd.to_datetime(result.trade_date).dt.date
    context = market[["trade_date", "advancer_ratio", "above_ma60_ratio"]].copy()
    context["trade_date"] = pd.to_datetime(context.trade_date).dt.date
    context = context.drop_duplicates("trade_date")
    result = result.drop(columns=["advancer_ratio"], errors="ignore")
    if "above_ma60_ratio" in result:
        result = result.drop(columns=["above_ma60_ratio"])
    return result.merge(context, on="trade_date", how="left", validate="many_to_one")


def _strategy_frame(
    signal_frame: pd.DataFrame,
    gated: pd.DataFrame,
) -> pd.DataFrame:
    hits = gated.loc[
        gated.entry_hit,
        ["ts_code", "trade_date", "rank_score"],
    ].copy()
    hits["entry_hit"] = True
    base = signal_frame[["ts_code", "trade_date", HIT_COLUMN, SCORE_COLUMN]].copy()
    frame = base.merge(hits, on=["ts_code", "trade_date"], how="left", validate="one_to_one")
    frame[HIT_COLUMN] = frame.entry_hit.fillna(False).astype("boolean")
    frame[SCORE_COLUMN] = pd.to_numeric(frame.rank_score, errors="coerce")
    return frame.drop(columns=["entry_hit", "rank_score"])


def _write_candidate(
    directory: Path,
    result: Any,
    trades: list[dict[str, Any]],
    spec: Any,
    *,
    market_variant: str,
    exit_variant: str,
) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    result.equity_curve.reset_index().to_csv(directory / "equity.csv", index=False)
    pd.DataFrame(trades).to_csv(directory / "trades.csv", index=False)
    payload = spec.model_dump(mode="json", by_alias=True, exclude_none=True)
    payload["d19_market_variant"] = market_variant
    payload["d19_exit_variant"] = exit_variant
    (directory / "strategy.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
    )


def run_study(
    *,
    output: Path,
    d17_manifest: Path,
    start: date = START_DATE,
    end: date = END_DATE,
    settings: QuantSettings | None = None,
) -> dict[str, object]:
    """Run frozen D19 selection and exit stages."""
    settings = settings or QuantSettings.from_env()
    d17 = json.loads(d17_manifest.read_text(encoding="utf-8"))
    if (
        d17.get("status") != "complete"
        or not d17.get("audit", {}).get("passed")
        or not d17.get("audit", {}).get("strategy_gate_passed")
    ):
        raise ValueError("D17 manifest must be complete, audited, and promoted")
    cache = Path(d17["inputs"]["candidate_cache"])
    if _sha256(cache) != d17["inputs"]["candidate_cache_sha256"]:
        raise ValueError("D17 candidate cache hash mismatch")
    d17_rows = pd.read_csv(d17_manifest.parent / "comparison.csv")
    d17_baseline = d17_rows.loc[
        d17_rows.variant.eq("cash_value_breadth_rebound_technical")
    ].iloc[0].to_dict()

    output.mkdir(parents=True, exist_ok=True)
    repository = QuantRepository(settings.db_path, read_only=True)
    try:
        master, _ = _strategy("strategy_one_d19_master", "fixed20_stop7")
        warmup = _factor_warmup_start(repository, master, start)
        factor_bars = repository.load_standard_bars(warmup, end)
        bars = factor_bars.loc[factor_bars.trade_date.ge(start), ENGINE_BAR_COLUMNS].copy()
        signal_frame = build_signal_frame(
            master, factor_bars, cache_dir=settings.db_path.parent / "factor_cache"
        )
        market = repository.load_market_states(start, end, "market.v1")
        candidates = _prepare_candidates(pd.read_parquet(cache), market)
        costs = CostModel.load_defaults()
        actions = CorporateActionBook(repository.load_corporate_actions(start, end))
        benchmark = _benchmark(repository, start, end)
        comparison_rows: list[dict[str, Any]] = []
        yearly_rows: list[dict[str, Any]] = []
        exit_rows: list[dict[str, Any]] = []
        run_cache: dict[tuple[str, str], dict[str, Any]] = {}

        def run_candidate(market_variant: str, exit_variant: str) -> dict[str, Any]:
            key = (market_variant, exit_variant)
            if key in run_cache:
                return run_cache[key]
            candidate_id = f"{market_variant}__{exit_variant}"
            print(json.dumps({"stage": "candidate", "candidate_id": candidate_id}), flush=True)
            spec, _ = _strategy(candidate_id, "fixed20_stop7")
            gated = apply_market_variant(candidates, market_variant)
            frame = _strategy_frame(signal_frame, gated)
            _reset_order_counter()
            signal_count = count_entry_signals(spec, frame, start)
            if exit_variant == "fixed20_stop7":
                rules = _StrategyOneExitRules(spec, frame, bars, params=FIXED_EXIT_PARAMS)
            else:
                stages = {"pure3221_stage1": 1, "pure3221_stage2": 2, "pure3221_full": 3}[exit_variant]
                rules = Pure3221ExitRules(
                    spec, frame, bars, params=FIXED_EXIT_PARAMS, stage_count=stages
                )
            raw_executor = _SignalExecutor(spec, frame, rules, costs)
            executor: Callable[[date, Any, Any], list[OrderRequest]] = raw_executor
            if market_variant == "union_low_mid_5slot":
                strong_only_dates = set(
                    gated.loc[gated.strong_only_day.astype(bool), "trade_date"]
                )
                executor = RegimePositionCap(raw_executor, strong_only_dates)
            engine = BacktestEngine(
                bars,
                1_000_000.0,
                costs,
                valuation_field="close",
                corporate_actions=actions,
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
            for segment, (segment_start, segment_end) in SEGMENTS.items():
                values = _segment_metrics(trades, segment_start, segment_end)
                metrics.update({f"{segment}_{name}": value for name, value in values.items()})
                portfolio_values = _portfolio_segment_metrics(
                    result.equity_curve, segment_start, segment_end
                )
                metrics.update({
                    f"{segment}_{name}": value
                    for name, value in portfolio_values.items()
                })
            oos = _segment_metrics(trades, date(2021, 1, 1), date(2026, 12, 31))
            metrics.update({f"oos_{name}": value for name, value in oos.items()})
            yearly = yearly_event_rows(candidate_id, trades)
            metrics["positive_years_2021_2026"] = sum(
                int(row["year"]) >= 2021 and float(row["average_return"]) > 0
                for row in yearly
            )
            row = {
                "candidate_id": candidate_id,
                "market_variant": market_variant,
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
                "candidate_id": candidate_id, "reason": reason, "count": count
            } for reason, count in reasons.items())
            _write_candidate(
                output / "candidates" / candidate_id,
                result,
                trades,
                spec,
                market_variant=market_variant,
                exit_variant=exit_variant,
            )
            run_cache[key] = row
            return row

        selection_rows = [
            run_candidate(variant, "fixed20_stop7") for variant in MARKET_VARIANTS
        ]
        selected_market_row = _selection_winner(selection_rows)
        selected_market = str(selected_market_row["market_variant"])
        exit_rows_stage = [
            run_candidate(selected_market, variant) for variant in EXIT_VARIANTS
        ]
        selected_row, upgrade = _final_winner(exit_rows_stage, d17_baseline)
        official = (
            str(selected_row["candidate_id"])
            if upgrade["passed"]
            else "d17_cash_value_breadth_rebound_technical"
        )
        decisions = {
            "selected_market_variant": selected_market,
            "selected_candidate": selected_row["candidate_id"],
            "upgrade": upgrade,
            "official_strategy": official,
        }

        comparison = pd.DataFrame(comparison_rows).drop_duplicates("candidate_id").sort_values("candidate_id")
        yearly = pd.DataFrame(yearly_rows)
        exits = pd.DataFrame(exit_rows)
        comparison.to_csv(output / "comparison.csv", index=False)
        yearly.to_csv(output / "yearly.csv", index=False)
        exits.to_csv(output / "exit_reasons.csv", index=False)
        (output / "stage_decisions.json").write_text(
            json.dumps(_json_safe(decisions), ensure_ascii=False, indent=2), encoding="utf-8"
        )
        code_hashes = _runtime_code_hashes()
        code_hashes["research/strategy_one_d19.py"] = _sha256(Path(__file__))
        audit = {
            "passed": bool(
                len(selection_rows) == len(MARKET_VARIANTS)
                and len(exit_rows_stage) == len(EXIT_VARIANTS)
                and not comparison.candidate_id.duplicated().any()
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
                "d17_manifest_sha256": _sha256(d17_manifest),
                "candidate_cache": str(cache.resolve()),
                "candidate_cache_sha256": _sha256(cache),
                "runtime_code_files": code_hashes,
            },
            "frozen_thresholds": {
                "advancer_q80": ADVANCER_Q80,
                "above_ma60_q40": MA60_Q40,
                "above_ma60_q60": MA60_Q60,
            },
            "research_order": ["market_selection", "pure_3221_exit"],
            "audit": audit,
            "evidence_status": "retrospective portfolio backtest; thresholds preregistered from D2",
        }
        (output / "audit.json").write_text(
            json.dumps(_json_safe(audit), ensure_ascii=False, indent=2), encoding="utf-8"
        )
        (output / "manifest.json").write_text(
            json.dumps(_json_safe(manifest), ensure_ascii=False, indent=2), encoding="utf-8"
        )
        return {"comparison": comparison, "yearly": yearly, "audit": audit}
    finally:
        repository.close()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--d17-manifest", required=True, type=Path)
    parser.add_argument("--start", type=date.fromisoformat, default=START_DATE)
    parser.add_argument("--end", type=date.fromisoformat, default=END_DATE)
    args = parser.parse_args()
    run_study(
        output=args.output,
        d17_manifest=args.d17_manifest,
        start=args.start,
        end=args.end,
        settings=QuantSettings(db_path=args.db, runs_path=args.output / "runs"),
    )


if __name__ == "__main__":
    main()
