"""Portfolio backtest for double-five with cash-value and breadth gates."""
from __future__ import annotations

import argparse
from collections import Counter
from datetime import date
import hashlib
import json
from pathlib import Path
from typing import Any

import pandas as pd

from core.quant.analytics.metrics import compute_metrics
from core.quant.config import QuantSettings
from core.quant.contracts import OrderSide
from core.quant.data.repository import QuantRepository
from core.quant.engine.backtest import BacktestEngine
from core.quant.engine.costs import CostModel
from core.quant.engine.corporate_actions import CorporateActionBook
from core.quant.research.cash_value_transfer_study import build_cash_value_events
from core.quant.research.matrix import (
    ENGINE_BAR_COLUMNS,
    _benchmark,
    closed_episode_rows,
    count_entry_signals,
    event_metrics,
)
from core.quant.research.reversal_matrix import (
    _period_metrics,
    add_signal_dates,
    yearly_event_rows,
)
from core.quant.service import (
    _ExitRules,
    _SignalExecutor,
    _factor_warmup_start,
    _reset_order_counter,
)
from core.quant.strategy.evaluator import build_signal_frame
from core.quant.strategy.loader import parse_strategy
from core.quant.strategy.zg_exit import prepare_zg_exit_frames


START_DATE = date(2016, 1, 4)
END_DATE = date(2026, 8, 27)
LOW_BREADTH_BOUNDARY = 0.19276864724484388
LOW_HALF_BREADTH_BOUNDARY = 0.3113486779233738
FACTOR_REF = "price_volume.double_up_five.v1"
HIT_COLUMN = f"{FACTOR_REF}.hit"
SCORE_COLUMN = f"{FACTOR_REF}.score_0_100"
VARIANTS = (
    "base", "cash_value", "low_breadth", "cash_value_low_breadth",
    "cash_value_breadth_rebound", "cash_value_breadth_rebound_technical",
)
EXIT_MODES = ("zg3221", "fixed20", "fixed20_stop7")
STUDY_VERSION = "cash-breadth-reversal-portfolio.d17.v1"


def _runtime_code_hashes() -> dict[str, str]:
    """Hash the code paths that can change candidate selection or PnL."""
    quant_root = Path(__file__).resolve().parents[1]
    relative_paths = (
        "analytics/metrics.py",
        "data/repository.py",
        "engine/backtest.py",
        "engine/constraints.py",
        "engine/corporate_actions.py",
        "engine/costs.py",
        "research/cash_breadth_reversal_backtest.py",
        "research/cash_value_transfer_study.py",
        "research/financial_point_in_time.py",
        "service.py",
    )
    return {
        relative: hashlib.sha256((quant_root / relative).read_bytes()).hexdigest()
        for relative in relative_paths
    }


def apply_candidate_gate(frame: pd.DataFrame, variant: str) -> pd.DataFrame:
    required = {
        "raw_hit", "cash_hit", "low_breadth_hit",
        "breadth_rebound_hit", "factor_score", "technical_score",
    }
    missing = required.difference(frame.columns)
    if missing:
        raise ValueError(f"missing candidate gate columns: {sorted(missing)}")
    if variant not in VARIANTS:
        raise ValueError(f"unknown candidate gate: {variant}")
    result = frame.copy()
    raw = result.raw_hit.fillna(False).astype(bool)
    cash = result.cash_hit.fillna(False).astype(bool)
    breadth = result.low_breadth_hit.fillna(False).astype(bool)
    rebound = result.breadth_rebound_hit.fillna(False).astype(bool)
    if variant == "base":
        hit = raw
        rank_score = pd.to_numeric(result.technical_score, errors="coerce")
    elif variant == "cash_value":
        hit = raw & cash
        rank_score = pd.to_numeric(result.factor_score, errors="coerce")
    elif variant == "low_breadth":
        hit = raw & breadth
        rank_score = pd.to_numeric(result.technical_score, errors="coerce")
    elif variant == "cash_value_low_breadth":
        hit = raw & cash & breadth
        rank_score = pd.to_numeric(result.factor_score, errors="coerce")
    elif variant == "cash_value_breadth_rebound":
        hit = raw & cash & rebound
        rank_score = pd.to_numeric(result.factor_score, errors="coerce")
    else:
        hit = raw & cash & rebound
        rank_score = pd.to_numeric(result.technical_score, errors="coerce")
    result["entry_hit"] = hit.astype(bool)
    result["rank_score"] = rank_score
    return result


def _strategy(
    strategy_id: str,
    exit_mode: str = "zg3221",
    *,
    max_positions: int = 10,
):
    if exit_mode not in EXIT_MODES:
        raise ValueError(f"unknown exit mode: {exit_mode}")
    if max_positions <= 0:
        raise ValueError("max_positions must be positive")
    exit_profile = "zg_3221_v1" if exit_mode == "zg3221" else "trend_risk_v1"
    exit_params = (
        {}
        if exit_mode == "zg3221"
        else {
            "ma20_break_days": 10_000,
            "stop_loss_pct": 0.07 if exit_mode == "fixed20_stop7" else 1.0,
            "trailing_activate_pct": 1_000.0,
            "trailing_drawdown_pct": 1.0,
            "max_holding_days": 20,
        }
    )
    spec = parse_strategy({
        "strategy_id": strategy_id,
        "version": "1.0.0",
        "universe": "current_mainboard_non_st",
        "factors": [{"name": FACTOR_REF}],
        "entry": {"field": HIT_COLUMN, "op": "eq", "value": True},
        "exit_profile": exit_profile,
        "ranking": {"field": SCORE_COLUMN, "direction": "desc"},
        "portfolio": {
            "max_positions": max_positions,
            "target_weight": 1.0 / max_positions,
            "initial_capital": 1_000_000,
        },
        "execution": {
            "signal_at": "close", "fill_at": "next_open",
            "entry_fill_at": "next_open", "exit_fill_at": "next_open",
        },
    })
    return spec, exit_params


def build_candidate_frame(
    repository: QuantRepository,
    database: Path,
    signal_frame: pd.DataFrame,
    d6_cache: Path,
    start: date,
    end: date,
) -> pd.DataFrame:
    work = signal_frame[["ts_code", "trade_date", HIT_COLUMN, SCORE_COLUMN]].copy()
    work["trade_date"] = pd.to_datetime(work.trade_date)
    work = work.loc[work.trade_date.dt.date.between(start, end)].copy()
    work = work.rename(columns={HIT_COLUMN: "raw_hit", SCORE_COLUMN: "technical_score"})
    raw_events = work.loc[work.raw_hit.fillna(False)].copy()
    raw_events = raw_events.rename(columns={"trade_date": "signal_date"})
    raw_events["signal_id"] = "double5"
    raw_events["slot_return"] = 0.0
    raw_events["period"] = "discovery"
    scored = build_cash_value_events(
        database,
        d6_cache,
        raw_events[["signal_id", "ts_code", "signal_date", "slot_return", "period"]],
    )
    cash = scored[["ts_code", "signal_date", "factor_score", "factor_hit"]].rename(
        columns={"signal_date": "trade_date", "factor_hit": "cash_hit"}
    )
    work = work.merge(cash, on=["ts_code", "trade_date"], how="left", validate="one_to_one")
    market = repository.load_market_states(start, end, "market.v1")
    market["trade_date"] = pd.to_datetime(market.trade_date)
    market = market.sort_values("trade_date", kind="stable")
    market["above_ma20_ratio_lag5"] = market.above_ma20_ratio.shift(5)
    breadth = market[[
        "trade_date", "above_ma20_ratio", "above_ma20_ratio_lag5",
        "above_ma60_ratio",
    ]].drop_duplicates("trade_date")
    work = work.merge(breadth, on="trade_date", how="left", validate="many_to_one")
    work["low_breadth_hit"] = pd.to_numeric(
        work.above_ma60_ratio, errors="coerce"
    ).le(LOW_BREADTH_BOUNDARY)
    work["breadth_rebound_hit"] = (
        pd.to_numeric(work.above_ma60_ratio, errors="coerce")
        .le(LOW_HALF_BREADTH_BOUNDARY)
        & pd.to_numeric(work.above_ma20_ratio, errors="coerce").gt(
            pd.to_numeric(work.above_ma20_ratio_lag5, errors="coerce")
        )
    )
    # Restore the engine's canonical Python ``date`` key after point-in-time
    # joins, which use pandas timestamps for safe year/date operations.
    work["trade_date"] = pd.to_datetime(work.trade_date).dt.date
    return work


def _json_safe(value: Any) -> Any:
    if isinstance(value, dict):
        return {key: _json_safe(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_json_safe(item) for item in value]
    if hasattr(value, "item"):
        return value.item()
    return value


def run_study(
    *,
    output: Path,
    d6_manifest: Path,
    d13_manifest: Path,
    start: date = START_DATE,
    end: date = END_DATE,
    exit_mode: str = "zg3221",
    target_variant: str = "cash_value_low_breadth",
    max_positions: int = 10,
    target_only: bool = False,
    settings: QuantSettings | None = None,
) -> dict[str, object]:
    settings = settings or QuantSettings.from_env()
    d6 = json.loads(d6_manifest.read_text(encoding="utf-8"))
    d13 = json.loads(d13_manifest.read_text(encoding="utf-8"))
    if d6.get("status") != "complete" or not d6.get("audit", {}).get("passed"):
        raise ValueError("D6 manifest must be complete and audited")
    if (
        d13.get("status") != "complete"
        or not d13.get("audit", {}).get("passed")
        or "book_positive_cash" not in d13.get("confirmed_factors", [])
    ):
        raise ValueError("D13 must be audited and confirm book_positive_cash")
    output.mkdir(parents=True, exist_ok=True)
    repository = QuantRepository(settings.db_path, read_only=True)
    try:
        master, resolved_exit_params = _strategy(
            "double5_gate_master", exit_mode,
            max_positions=max_positions,
        )
        warmup = _factor_warmup_start(repository, master, start)
        factor_bars = repository.load_standard_bars(warmup, end)
        bars = factor_bars.loc[
            factor_bars.trade_date.ge(start), ENGINE_BAR_COLUMNS
        ].copy()
        signal_frame = build_signal_frame(
            master, factor_bars,
            cache_dir=settings.db_path.parent / "factor_cache",
        )
        candidate_cache = (
            settings.db_path.parent / "research_cache"
            / "cash-breadth-reversal"
            / (
                f"{d6['signature'][:12]}-{d13['signature'][:12]}-"
                f"{start:%Y%m%d}-{end:%Y%m%d}-v3.parquet"
            )
        )
        if candidate_cache.exists():
            candidates = pd.read_parquet(candidate_cache)
            candidates["trade_date"] = pd.to_datetime(
                candidates.trade_date
            ).dt.date
        else:
            candidates = build_candidate_frame(
                repository, settings.db_path, signal_frame,
                Path(d6["cache"]), start, end
            )
            candidate_cache.parent.mkdir(parents=True, exist_ok=True)
            candidates.to_parquet(
                candidate_cache, index=False, compression="zstd"
            )
        zg_frames = prepare_zg_exit_frames(factor_bars)
        cost_model = CostModel.load_defaults()
        corporate_actions = repository.load_corporate_actions(start, end)
        benchmark = _benchmark(repository, start, end)
        comparison_rows: list[dict[str, object]] = []
        yearly_rows: list[dict[str, object]] = []
        exit_rows: list[dict[str, object]] = []
        run_variants = (target_variant,) if target_only else VARIANTS
        for variant in run_variants:
            print(json.dumps({"stage": "variant", "variant": variant}, ensure_ascii=False), flush=True)
            spec, exit_params = _strategy(
                f"double5__{variant}", exit_mode,
                max_positions=max_positions,
            )
            gated = apply_candidate_gate(candidates, variant)
            frame = signal_frame.merge(
                gated[["ts_code", "trade_date", "entry_hit", "rank_score"]],
                on=["ts_code", "trade_date"], how="left", validate="one_to_one",
                suffixes=("", "_gate"),
            )
            frame[HIT_COLUMN] = frame.entry_hit.fillna(False).astype("boolean")
            frame[SCORE_COLUMN] = pd.to_numeric(frame.rank_score, errors="coerce")
            frame = frame.drop(columns=["entry_hit", "rank_score"])
            _reset_order_counter()
            signal_count = count_entry_signals(spec, frame, start)
            exit_rules = _ExitRules(
                spec, frame, bars, params=exit_params, zg_frames=zg_frames
            )
            executor = _SignalExecutor(spec, frame, exit_rules, cost_model)
            engine = BacktestEngine(
                bars, 1_000_000.0, cost_model, valuation_field="close",
                corporate_actions=CorporateActionBook(corporate_actions),
            )
            result = engine.run(executor)
            metrics = compute_metrics(
                result.equity_curve, result.fills, decisions=result.decisions,
                benchmark=benchmark,
                corporate_actions=result.corporate_actions,
            )
            trades = add_signal_dates(
                closed_episode_rows(result.fills, result.corporate_actions),
                result.orders, result.fills,
            )
            metrics.update(event_metrics(
                trades, signal_count=signal_count,
                buy_event_count=sum(fill.side == OrderSide.BUY for fill in result.fills),
            ))
            metrics.update({
                f"oos_{key}": value
                for key, value in _period_metrics(trades, start=date(2021, 1, 1)).items()
            })
            comparison_rows.append({"variant": variant, **metrics})
            yearly_rows.extend(yearly_event_rows(variant, trades))
            reasons = Counter(
                fill.reason or "unknown"
                for fill in result.fills if fill.side == OrderSide.SELL
            )
            exit_rows.extend({
                "variant": variant, "reason": reason, "count": count,
            } for reason, count in reasons.items())
            directory = output / variant
            directory.mkdir(exist_ok=True)
            result.equity_curve.reset_index().to_csv(
                directory / "equity.csv", index=False
            )
            pd.DataFrame(trades).to_csv(directory / "trades.csv", index=False)
            (directory / "strategy.json").write_text(
                json.dumps(spec.model_dump(mode="json", by_alias=True, exclude_none=True), ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
        comparison = pd.DataFrame(comparison_rows)
        yearly = pd.DataFrame(yearly_rows)
        exits = pd.DataFrame(exit_rows)
        comparison.to_csv(output / "comparison.csv", index=False)
        yearly.to_csv(output / "yearly.csv", index=False)
        exits.to_csv(output / "exit_reasons.csv", index=False)
        combo = comparison.set_index("variant").loc[target_variant]
        confirmation_yearly = yearly.loc[
            yearly.strategy_id.eq(target_variant) & yearly.year.ge(2021)
        ]
        gates = {
            "annualized_return_ge_8pct": float(combo.annualized_return) >= 0.08,
            "max_drawdown_le_25pct": float(combo.max_drawdown) <= 0.25,
            "portfolio_profit_factor_ge_1_10": float(combo.profit_factor) >= 1.10,
            "oos_event_average_gt_0_5pct": float(combo.oos_average_event_return) > 0.5,
            "oos_event_profit_factor_ge_1_10": float(combo.oos_event_profit_factor) >= 1.10,
            "oos_positive_years_5_of_6": int(confirmation_yearly.average_return.gt(0).sum()) >= 5,
            "minimum_oos_trades_100": float(combo.oos_closed_event_count) >= 100,
        }
        audit = {
            "passed": bool(
                len(comparison) == len(run_variants)
                and set(comparison.variant) == set(run_variants)
            ),
            "variants": list(run_variants),
            "target_variant": target_variant,
            "gates": gates,
            "strategy_gate_passed": bool(all(gates.values())),
        }
        runtime_hashes = _runtime_code_hashes()
        manifest = {
            "version": STUDY_VERSION, "status": "complete",
            "inputs": {
                "d6": d6["signature"],
                "d13": d13["signature"],
                "database_version": repository.data_version(),
                "candidate_cache": str(candidate_cache.resolve()),
                "candidate_cache_sha256": hashlib.sha256(
                    candidate_cache.read_bytes()
                ).hexdigest(),
                "runtime_code_sha256": hashlib.sha256(
                    json.dumps(runtime_hashes, sort_keys=True).encode()
                ).hexdigest(),
                "runtime_code_files": runtime_hashes,
            },
            "rules": {
                "universe": (
                    "point-in-time historical A-share mainboard; entries exclude "
                    "approximate historical ST intervals"
                ),
                "entry": "double5 v1 close signal, next-open execution",
                "cash_value": "q_ocf_to_sales > 0 and industry book-yield percentile >= 0.80",
                "low_breadth": f"above_ma60_ratio <= {LOW_BREADTH_BOUNDARY}",
                "breadth_rebound": (
                    f"above_ma60_ratio <= {LOW_HALF_BREADTH_BOUNDARY} and "
                    "above_ma20_ratio > its 5-session lag"
                ),
                "target_variant": target_variant,
                "ranking": (
                    "double5 v1 technical score descending"
                    if target_variant.endswith("_technical")
                    else "cash-value factor score descending"
                ),
                "exit_mode": exit_mode,
                "exit_profile": (
                    "zg_3221_v1" if exit_mode == "zg3221"
                    else (
                        "fixed 20 trading sessions with 7% stop"
                        if exit_mode == "fixed20_stop7"
                        else "fixed 20 trading sessions"
                    )
                ),
                "resolved_exit_params": resolved_exit_params,
                "max_positions": max_positions,
                "target_weight": 1.0 / max_positions,
            },
            "audit": audit,
            "evidence_status": "retrospective portfolio backtest; all historical periods have been examined",
        }
        (output / "audit.json").write_text(
            json.dumps(_json_safe(audit), ensure_ascii=False, indent=2), encoding="utf-8"
        )
        (output / "manifest.json").write_text(
            json.dumps(_json_safe(manifest), ensure_ascii=False, indent=2), encoding="utf-8"
        )
        print(json.dumps({
            "stage": "complete", "strategy_gate_passed": audit["strategy_gate_passed"],
        }, ensure_ascii=False), flush=True)
        return {"comparison": comparison, "yearly": yearly, "audit": audit}
    finally:
        repository.close()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--d6-manifest", required=True, type=Path)
    parser.add_argument("--d13-manifest", required=True, type=Path)
    parser.add_argument("--start", type=date.fromisoformat, default=START_DATE)
    parser.add_argument("--end", type=date.fromisoformat, default=END_DATE)
    parser.add_argument("--exit-mode", choices=EXIT_MODES, default="zg3221")
    parser.add_argument(
        "--target-variant", choices=VARIANTS,
        default="cash_value_low_breadth",
    )
    parser.add_argument("--max-positions", type=int, default=10)
    parser.add_argument("--target-only", action="store_true")
    values = parser.parse_args()
    run_study(
        output=values.output, d6_manifest=values.d6_manifest,
        d13_manifest=values.d13_manifest,
        start=values.start, end=values.end,
        exit_mode=values.exit_mode,
        target_variant=values.target_variant,
        max_positions=values.max_positions,
        target_only=values.target_only,
        settings=QuantSettings(
            db_path=values.db,
            runs_path=values.output / "runs",
        ),
    )


if __name__ == "__main__":
    main()
