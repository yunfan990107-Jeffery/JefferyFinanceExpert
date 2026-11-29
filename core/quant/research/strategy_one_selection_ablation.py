"""Controlled D23 portfolio ablation of two point-in-time selection gates."""

from __future__ import annotations

import argparse
from datetime import date
import json
import os
from pathlib import Path
from typing import Any

import pandas as pd

from core.quant.analytics.metrics import compute_metrics
from core.quant.config import QuantSettings
from core.quant.contracts import OrderSide
from core.quant.data.repository import QuantRepository
from core.quant.engine.backtest import BacktestEngine
from core.quant.engine.corporate_actions import CorporateActionBook
from core.quant.engine.costs import CostModel
from core.quant.research.cash_breadth_reversal_backtest import _json_safe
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
    _d21_warmup_start,
    apply_ranking_variant,
    build_rank_state,
    portfolio_segment_metrics,
)
from core.quant.research.strategy_one_d23 import (
    RecentCohortPositionCap,
    strategy_for_d23_variant,
)
from core.quant.research.strategy_one_optimization import (
    SEGMENTS,
    _StrategyOneExitRules,
    _segment_metrics,
)
from core.quant.research.strategy_one_unlimited import (
    DEFAULT_D23_MANIFEST,
    _sha256,
    validate_frozen_inputs,
)
from core.quant.service import _SignalExecutor, _reset_order_counter
from core.quant.strategy.evaluator import build_signal_frame


DEFAULT_OUTPUT = Path("research/backtests/2026-09-28-strategy-one-selection-ablation")
VARIANTS = ("d23_baseline", "breadth_rebound_only", "exclude_hot_industry_60d")


def _industry_context(
    repository: QuantRepository, entry_keys: pd.DataFrame
) -> pd.DataFrame:
    keys = entry_keys.copy()
    keys["trade_date"] = pd.to_datetime(keys.trade_date).dt.date
    repository.connection.register("selection_entry_keys", keys)
    context = repository.connection.execute(
        """SELECT k.ts_code, k.trade_date,
                  TRY_CAST(json_extract_string(s.payload_json,
                    '$.industry_excess_return_60d') AS DOUBLE) AS industry_excess_60d
           FROM selection_entry_keys k
           LEFT JOIN raw_industry_member i
             ON k.ts_code = i.ts_code AND k.trade_date >= i.in_date
             AND (i.out_date IS NULL OR k.trade_date < i.out_date)
           LEFT JOIN industry_state_daily s
             ON k.trade_date = s.trade_date AND i.index_code = s.index_code
             AND s.feature_version = 'industry.sw_l1.v1'"""
    ).df()
    context["trade_date"] = pd.to_datetime(context.trade_date).dt.date
    if len(context) != len(keys) or context.duplicated(["ts_code", "trade_date"]).any():
        raise ValueError("industry point-in-time mapping is not one-to-one")
    return context


def _variant_candidates(
    ranked: pd.DataFrame,
    variant: str,
    industry: pd.DataFrame,
    hot_threshold: float,
) -> pd.DataFrame:
    if variant not in VARIANTS:
        raise ValueError(f"unknown selection variant: {variant}")
    candidate = ranked.copy()
    if variant == "breadth_rebound_only":
        candidate["entry_hit"] = (
            candidate.entry_hit.fillna(False).astype(bool)
            & ~candidate.strong_only_day.fillna(False).astype(bool)
        )
    elif variant == "exclude_hot_industry_60d":
        hot = industry.loc[
            industry.industry_excess_60d.gt(hot_threshold),
            ["ts_code", "trade_date"],
        ]
        hot_index = pd.MultiIndex.from_frame(hot)
        current_index = pd.MultiIndex.from_frame(candidate[["ts_code", "trade_date"]])
        candidate["entry_hit"] = (
            candidate.entry_hit.fillna(False).astype(bool)
            & ~current_index.isin(hot_index)
        )
    return candidate


def run_study(
    *,
    output: Path = DEFAULT_OUTPUT,
    d23_manifest: Path = DEFAULT_D23_MANIFEST,
    settings: QuantSettings | None = None,
) -> dict[str, Any]:
    settings = settings or QuantSettings.from_env()
    manifest = json.loads(d23_manifest.read_text(encoding="utf-8"))
    cache = validate_frozen_inputs(manifest, settings)
    start = date.fromisoformat(manifest["period"]["start"])
    end = date.fromisoformat(manifest["period"]["end"])
    official = pd.read_csv(d23_manifest.parent / "comparison.csv")
    official = official.loc[official.candidate_id.eq("recent_cohort_any_loss_cap5")]
    if len(official) != 1:
        raise ValueError("official D23 comparison is not unique")

    repository = QuantRepository(settings.db_path, read_only=True)
    try:
        if repository.data_version() != manifest["inputs"]["database_version"]:
            raise ValueError("database version differs from frozen D23 run")
        spec = strategy_for_d23_variant("recent_cohort_any_loss_cap5")
        warmup = _d21_warmup_start(repository, spec, start)
        print("[selection] loading bars and signals", flush=True)
        factor_bars = repository.load_standard_bars(warmup, end)
        bars = factor_bars.loc[
            factor_bars.trade_date.ge(start), ENGINE_BAR_COLUMNS
        ].copy()
        signal_frame = build_signal_frame(
            spec, factor_bars,
            cache_dir=settings.db_path.parent / "factor_cache",
        )
        market = repository.load_market_states(start, end, "market.v1")
        parquet_path = Path(os.path.relpath(cache.resolve(), Path.cwd())).as_posix()
        candidates = _prepare_candidates(pd.read_parquet(parquet_path), market)
        market_gated = apply_market_variant(candidates, "union_low_mid_5slot")
        entry_keys = market_gated.loc[
            market_gated.entry_hit.fillna(False).astype(bool),
            ["ts_code", "trade_date"],
        ].drop_duplicates()
        industry = _industry_context(repository, entry_keys)
        discovery = industry.loc[
            industry.trade_date.le(date(2020, 12, 31)), "industry_excess_60d"
        ].dropna()
        if len(discovery) < 100:
            raise ValueError("insufficient discovery signals for industry threshold")
        hot_threshold = float(discovery.quantile(0.75))
        rank_state = build_rank_state(factor_bars, entry_keys)
        ranked = apply_ranking_variant(market_gated, rank_state, "ma_depth_20")

        costs = CostModel.load_defaults()
        actions = CorporateActionBook(repository.load_corporate_actions(start, end))
        benchmark = _benchmark(repository, start, end)
        strong_only_dates = set(
            market_gated.loc[
                market_gated.strong_only_day.fillna(False).astype(bool),
                "trade_date",
            ]
        )
        output.mkdir(parents=True, exist_ok=True)
        comparisons: list[dict[str, Any]] = []
        yearly_rows: list[dict[str, Any]] = []
        for variant in VARIANTS:
            print(f"[selection] backtest {variant}", flush=True)
            gated = _variant_candidates(ranked, variant, industry, hot_threshold)
            frame = _strategy_frame(signal_frame, gated)
            rules = _StrategyOneExitRules(spec, frame, bars, params=FIXED_EXIT_PARAMS)
            raw = _SignalExecutor(spec, frame, rules, costs)
            executor = RecentCohortPositionCap(
                RegimePositionCap(raw, strong_only_dates), rule="any_loss"
            )
            _reset_order_counter()
            result = BacktestEngine(
                bars, 1_000_000.0, costs,
                valuation_field="close", corporate_actions=actions,
            ).run(executor)
            metrics = compute_metrics(
                result.equity_curve, result.fills,
                decisions=result.decisions, benchmark=benchmark,
                corporate_actions=result.corporate_actions,
            )
            trades = add_signal_dates(
                closed_episode_rows(result.fills, result.corporate_actions),
                result.orders, result.fills,
            )
            metrics.update(event_metrics(
                trades,
                signal_count=count_entry_signals(spec, frame, start),
                buy_event_count=sum(fill.side == OrderSide.BUY for fill in result.fills),
            ))
            for segment, (segment_start, segment_end) in SEGMENTS.items():
                metrics.update({
                    f"{segment}_{name}": value for name, value in
                    _segment_metrics(trades, segment_start, segment_end).items()
                })
                metrics.update({
                    f"{segment}_{name}": value for name, value in
                    portfolio_segment_metrics(
                        result.equity_curve, segment_start, segment_end
                    ).items()
                })
            comparisons.append({"candidate_id": variant, **metrics})
            yearly_rows.extend(yearly_event_rows(variant, trades))
            candidate_dir = output / variant
            candidate_dir.mkdir(exist_ok=True)
            pd.DataFrame(trades).to_csv(candidate_dir / "trades.csv", index=False)
            result.equity_curve.reset_index().to_csv(
                candidate_dir / "equity.csv", index=False
            )

        comparison = pd.DataFrame(comparisons)
        baseline = comparison.iloc[0]
        expected = official.iloc[0]
        parity_fields = (
            "annualized_return", "max_drawdown", "sharpe",
            "closed_event_count", "average_event_return", "event_profit_factor",
        )
        parity = {
            field: abs(float(baseline[field]) - float(expected[field])) < 1e-8
            for field in parity_fields
        }
        if not all(parity.values()):
            raise ValueError(f"D23 baseline parity failed: {parity}")
        comparison.to_csv(output / "comparison.csv", index=False)
        pd.DataFrame(yearly_rows).to_csv(output / "yearly.csv", index=False)
        summary = {
            "version": "strategy-one-selection-ablation.v1",
            "status": "complete", "baseline_parity": parity,
            "period": manifest["period"],
            "database_version": repository.data_version(),
            "d23_manifest_sha256": _sha256(d23_manifest),
            "candidate_cache_sha256": _sha256(cache),
            "industry_hot_threshold_from_2016_2020_signals": hot_threshold,
            "discovery_signal_count_with_industry_data": len(discovery),
            "variants": list(VARIANTS),
            "comparison_sha256": _sha256(output / "comparison.csv"),
        }
        (output / "manifest.json").write_text(
            json.dumps(_json_safe(summary), ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        return summary
    finally:
        repository.close()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    args = parser.parse_args()
    print(json.dumps(_json_safe(run_study(output=args.output)), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
