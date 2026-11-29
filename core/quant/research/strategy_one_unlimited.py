"""Census of every executable D23 signal without a portfolio position cap."""

from __future__ import annotations

import argparse
from collections import Counter
from datetime import date
import hashlib
import json
from pathlib import Path
from typing import Any

import pandas as pd

from core.quant.config import QuantSettings
from core.quant.contracts import OrderSide
from core.quant.data.repository import QuantRepository
from core.quant.engine.backtest import BacktestEngine
from core.quant.engine.corporate_actions import CorporateActionBook
from core.quant.engine.costs import CostModel
from core.quant.research.cash_breadth_reversal_backtest import _json_safe
from core.quant.research.matrix import (
    ENGINE_BAR_COLUMNS,
    closed_episode_rows,
    count_entry_signals,
    event_metrics,
    research_mode,
)
from core.quant.research.reversal_matrix import add_signal_dates, yearly_event_rows
from core.quant.research.strategy_one_d19 import (
    FIXED_EXIT_PARAMS,
    _prepare_candidates,
    _strategy_frame,
    apply_market_variant,
)
from core.quant.research.strategy_one_d21 import (
    _d21_warmup_start,
    apply_ranking_variant,
    build_rank_state,
)
from core.quant.research.strategy_one_d23 import strategy_for_d23_variant
from core.quant.research.strategy_one_optimization import (
    SEGMENTS,
    _StrategyOneExitRules,
    _segment_metrics,
)
from core.quant.service import _SignalExecutor, _reset_order_counter
from core.quant.strategy.evaluator import build_signal_frame


DEFAULT_D23_MANIFEST = Path(
    "research/backtests/2026-09-22-d23-recent-cohort-risk/manifest.json"
)
DEFAULT_OUTPUT = Path(
    "research/backtests/2026-09-28-strategy-one-unlimited-signals"
)


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def validate_frozen_inputs(manifest: dict[str, Any], settings: QuantSettings) -> Path:
    """Reject a study that silently mixes different strategy code or market data."""
    if (
        manifest.get("status") != "complete"
        or not manifest.get("audit", {}).get("passed")
        or manifest.get("audit", {}).get("decisions", {}).get("official_strategy")
        != "recent_cohort_any_loss_cap5"
    ):
        raise ValueError("D23 manifest is not the audited official strategy")
    inputs = manifest["inputs"]
    if Path(inputs["database"]).resolve() != settings.db_path.resolve():
        raise ValueError("database path differs from frozen D23 run")
    cache = Path(inputs["candidate_cache"])
    if _sha256(cache) != inputs["candidate_cache_sha256"]:
        raise ValueError("frozen candidate cache hash mismatch")
    quant_root = Path(__file__).resolve().parents[1]
    for relative, expected in inputs["runtime_code_files"].items():
        if _sha256(quant_root / relative) != expected:
            raise ValueError(f"D23 runtime code drift: {relative}")
    return cache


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
    mode = research_mode("event")
    repository = QuantRepository(settings.db_path, read_only=True)
    try:
        if repository.data_version() != manifest["inputs"]["database_version"]:
            raise ValueError("database version differs from frozen D23 run")
        spec = strategy_for_d23_variant("recent_cohort_any_loss_cap5")
        warmup = _d21_warmup_start(repository, spec, start)
        print(f"[unlimited] loading bars {warmup}..{end}", flush=True)
        factor_bars = repository.load_standard_bars(warmup, end)
        bars = factor_bars.loc[
            factor_bars.trade_date.ge(start), ENGINE_BAR_COLUMNS
        ].copy()
        signal_frame = build_signal_frame(
            spec,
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
        ranked = apply_ranking_variant(
            market_gated,
            build_rank_state(factor_bars, entry_keys),
            "ma_depth_20",
        )
        frame = _strategy_frame(signal_frame, ranked)
        signal_count = count_entry_signals(spec, frame, start)
        print(f"[unlimited] qualifying stock-days: {signal_count}", flush=True)

        costs = CostModel.load_defaults()
        rules = _StrategyOneExitRules(
            spec, frame, bars, params=FIXED_EXIT_PARAMS
        )
        executor = _SignalExecutor(
            spec,
            frame,
            rules,
            costs,
            ignore_position_limit=mode.ignore_position_limit,
            fixed_entry_notional=mode.fixed_entry_notional,
        )
        _reset_order_counter()
        result = BacktestEngine(
            bars,
            mode.initial_capital,
            costs,
            valuation_field="close",
            corporate_actions=CorporateActionBook(
                repository.load_corporate_actions(start, end)
            ),
        ).run(executor)
        trades = add_signal_dates(
            closed_episode_rows(result.fills, result.corporate_actions),
            result.orders,
            result.fills,
        )
        buy_count = sum(fill.side == OrderSide.BUY for fill in result.fills)
        summary: dict[str, Any] = event_metrics(
            trades, signal_count=signal_count, buy_event_count=buy_count
        )
        summary.update({
            "winning_events": sum(float(row["net_pnl"]) > 0 for row in trades),
            "losing_events": sum(float(row["net_pnl"]) < 0 for row in trades),
            "flat_events": sum(float(row["net_pnl"]) == 0 for row in trades),
            "rejected_orders": result.reject_counts,
            "open_positions_at_end": sum(
                position.total_shares > 0
                for position in result.final_portfolio.positions.values()
            ),
            "gross_profit": sum(max(float(row["net_pnl"]), 0) for row in trades),
            "gross_loss": sum(min(float(row["net_pnl"]), 0) for row in trades),
            "net_pnl": sum(float(row["net_pnl"]) for row in trades),
        })
        for name, (segment_start, segment_end) in SEGMENTS.items():
            summary[name] = _segment_metrics(trades, segment_start, segment_end)
        yearly = yearly_event_rows("d23_unlimited", trades)
        exits = Counter(row["exit_reason"] for row in trades)

        output.mkdir(parents=True, exist_ok=True)
        pd.DataFrame(trades).to_csv(output / "trades.csv", index=False)
        pd.DataFrame(yearly).to_csv(output / "yearly.csv", index=False)
        pd.DataFrame(
            [{"exit_reason": key, "count": count} for key, count in exits.items()]
        ).to_csv(output / "exit_reasons.csv", index=False)
        (output / "summary.json").write_text(
            json.dumps(_json_safe(summary), ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        audit = {
            "version": "strategy-one-d23-unlimited.v1",
            "status": "complete",
            "d23_manifest_sha256": _sha256(d23_manifest),
            "database_version": repository.data_version(),
            "candidate_cache_sha256": _sha256(cache),
            "runner_sha256": _sha256(Path(__file__)),
            "trades_sha256": _sha256(output / "trades.csv"),
            "period": manifest["period"],
            "execution": {
                "entry": "signal close, next open",
                "exit": "7% close stop or 20 trading days, next open",
                "fixed_entry_notional": mode.fixed_entry_notional,
                "initial_cash": mode.initial_capital,
                "position_limit": None,
                "same_stock_reentry_during_holding": False,
            },
        }
        (output / "manifest.json").write_text(
            json.dumps(audit, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        print(json.dumps(_json_safe(summary), ensure_ascii=False, indent=2), flush=True)
        return summary
    finally:
        repository.close()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--d23-manifest", type=Path, default=DEFAULT_D23_MANIFEST)
    args = parser.parse_args()
    run_study(output=args.output, d23_manifest=args.d23_manifest)


if __name__ == "__main__":
    main()
