"""Run the preregistered D2 market and industry context-factor study."""
from __future__ import annotations

import argparse
from dataclasses import asdict, dataclass
from datetime import date
import hashlib
import inspect
import json
from pathlib import Path

import duckdb
import numpy as np
import pandas as pd

from core.quant.data.repository import QuantRepository
from core.quant.research.attribution_study import label_code_signature
from core.quant.research.context_factor_catalog import FACTORS, FactorLevel
from core.quant.research.context_factor_panels import (
    attach_stratum_controls,
    build_industry_day_panel,
    build_market_day_panel,
)
from core.quant.research.context_factor_statistics import (
    apply_validation_holm,
    assign_frozen_groups,
    classify_factor,
    evaluate_factor,
    summarize_groups,
)

STUDY_VERSION = "context-factors.d2.v1"
PERIODS = {
    "discovery": ("2016-01-01", "2021-01-01"),
    "validation": ("2021-01-01", "2024-01-01"),
    "retrospective_test": ("2024-01-01", None),
}


@dataclass(frozen=True)
class StudyConfig:
    database: Path
    d0_manifest: Path
    output: Path
    cache_dir: Path
    bootstrap_samples: int = 1000
    seed: int = 7


def load_d0_inputs(path: Path) -> tuple[dict, list[Path]]:
    manifest = json.loads(Path(path).read_text(encoding="utf-8"))
    if manifest.get("status") != "complete":
        raise ValueError("D0 manifest must be complete")
    if manifest.get("label_code_signature") != label_code_signature():
        raise ValueError("D0 label dependencies changed; regenerate labels")
    cache = Path(manifest["cache"])
    paths = sorted(cache.glob("batch-*.parquet"))
    if len(paths) != int(manifest.get("cache_batches", -1)):
        raise ValueError("D0 cache batch count mismatch")
    return manifest, paths


def run_analysis(
    market_panel: pd.DataFrame,
    industry_panel: pd.DataFrame,
    double5_panel: pd.DataFrame,
    *,
    calendars: dict[str, pd.DatetimeIndex],
    output: Path,
    samples: int,
    seed: int,
) -> dict[str, pd.DataFrame]:
    output = Path(output)
    output.mkdir(parents=True, exist_ok=True)
    boundaries_rows, group_rows, comparison_rows, yearly_rows, diagnostic_rows = [], [], [], [], []
    evaluations = {}
    for factor in FACTORS:
        panel = market_panel if factor.level is FactorLevel.MARKET else industry_panel
        result = evaluate_factor(
            panel, factor_id=factor.factor_id, source_column=factor.source_column,
            calendars=calendars, samples=samples, seed=seed,
            comparison_mode=("across_dates" if factor.level is FactorLevel.MARKET else "within_date"),
        )
        evaluations[factor.factor_id] = result
        boundaries_rows.append({
            "factor_id": factor.factor_id, "source_column": factor.source_column,
            "level": factor.level.value,
            **{f"q{n}_boundary": value for n, value in zip((20, 40, 60, 80), result["boundaries"])},
        })
        group_rows.append(result["groups"])
        comparison_rows.append(result["comparisons"])
        yearly_rows.append(result["yearly"])
        if factor.source_column in double5_panel:
            diagnostic = double5_panel.copy()
            diagnostic["quintile"] = assign_frozen_groups(
                diagnostic[factor.source_column], result["boundaries"]
            )
            outcomes = ["complete", "stress"]
            outcomes.extend(
                name for name in ("matched_complete_delta", "matched_stress_delta")
                if name in diagnostic
            )
            for outcome in outcomes:
                summary = summarize_groups(diagnostic, value=outcome)
                summary.insert(0, "factor_id", factor.factor_id)
                summary["outcome"] = outcome
                diagnostic_rows.append(summary)
    boundaries = pd.DataFrame(boundaries_rows)
    groups = pd.concat(group_rows, ignore_index=True)
    comparisons = apply_validation_holm(pd.concat(comparison_rows, ignore_index=True))
    yearly = pd.concat(yearly_rows, ignore_index=True)
    primary = comparisons.loc[
        comparisons.outcome.eq("mean_net")
        & comparisons.requested_block_length.eq(20)
    ]
    cards = []
    for factor in FACTORS:
        rows = primary.loc[primary.factor_id.eq(factor.factor_id)]
        validation = rows.loc[rows.period.eq("validation")].iloc[0]
        cards.append({
            "factor_id": factor.factor_id, "source_column": factor.source_column,
            "level": factor.level.value, "thesis": factor.thesis,
            "classification": classify_factor(rows),
            "validation_effect_pct_points": validation.estimate,
            "validation_lower": validation.lower, "validation_upper": validation.upper,
            "validation_p_holm": validation.p_holm,
            "validation_observed_dates": validation.observed_dates,
        })
    factor_cards = pd.DataFrame(cards)
    double5 = pd.concat(diagnostic_rows, ignore_index=True) if diagnostic_rows else pd.DataFrame()
    outputs = {
        "factor_cards": factor_cards, "boundaries": boundaries, "quintiles": groups,
        "comparisons": comparisons, "yearly": yearly, "double5_quintiles": double5,
    }
    for name, frame in outputs.items():
        frame.to_csv(output / f"{name}.csv", index=False)
    return outputs


def validate_outputs(outputs: dict[str, pd.DataFrame]) -> dict[str, object]:
    cards = outputs["factor_cards"]
    boundaries = outputs["boundaries"]
    comparisons = outputs["comparisons"]
    primary = comparisons.loc[
        comparisons.period.eq("validation")
        & comparisons.outcome.eq("mean_net")
        & comparisons.requested_block_length.eq(20)
    ]
    observed = pd.to_numeric(primary.observed_dates, errors="coerce").fillna(0).gt(0)
    expected = {factor.factor_id for factor in FACTORS}
    passed = (
        len(cards) == 12
        and set(cards.factor_id) == expected
        and cards.factor_id.nunique() == 12
        and len(boundaries) == 12
        and set(boundaries.factor_id) == expected
        and len(primary) == 12
        and set(primary.factor_id) == expected
        and int(observed.sum()) == 12
    )
    return {
        "passed": bool(passed),
        "factor_count": int(len(cards)),
        "primary_factor_count": int(len(primary)),
        "primary_factors_with_observations": int(observed.sum()),
    }


def _file_hash(paths: list[Path], payload: dict) -> str:
    digest = hashlib.sha256(json.dumps(payload, sort_keys=True).encode())
    for path in paths:
        digest.update(path.name.encode())
        digest.update(path.read_bytes())
    return digest.hexdigest()


def _atomic_parquet(frame: pd.DataFrame, path: Path) -> None:
    temporary = path.with_suffix(".partial.parquet")
    frame.to_parquet(temporary, index=False, compression="zstd")
    temporary.replace(path)


def _period_calendars(calendar: pd.DatetimeIndex) -> dict[str, pd.DatetimeIndex]:
    return {
        name: calendar[(calendar >= start) & (calendar < stop if stop else True)]
        for name, (start, stop) in PERIODS.items()
    }


def _load_context(repo: QuantRepository, start: date, end: date, d0: dict):
    market = repo.load_market_states(start, end, "market.v1")
    industry = repo.load_industry_states(start, end, "industry.sw_l1.v1")
    if market.empty or industry.empty:
        raise ValueError("market and industry context states must be populated")
    expected = sorted(d0["market_data_signatures"])
    if sorted(market.data_signature.unique()) != expected:
        raise ValueError("market data signature changed")
    if sorted(industry.data_signature.unique()) != expected:
        raise ValueError("industry data signature differs from D0 market data")
    market["trade_date"] = pd.to_datetime(market.trade_date)
    industry["trade_date"] = pd.to_datetime(industry.trade_date)
    if market.trade_date.duplicated().any():
        raise ValueError("market context has duplicate dates")
    if industry[["trade_date", "index_code"]].duplicated().any():
        raise ValueError("industry context has duplicate industry dates")
    return market, industry


def _build_panel_cache(
    label_paths: list[Path], market: pd.DataFrame, industry: pd.DataFrame,
    cache: Path, start_year: int, end_year: int,
) -> tuple[list[Path], list[Path], list[Path], dict]:
    cache.mkdir(parents=True, exist_ok=True)
    market_columns = [f.source_column for f in FACTORS if f.level is FactorLevel.MARKET]
    industry_columns = [f.source_column for f in FACTORS if f.level is FactorLevel.INDUSTRY]
    market_context = market[["trade_date", *market_columns]].rename(columns={"trade_date": "signal_date"})
    industry_context = industry[["trade_date", "index_code", *industry_columns]].rename(
        columns={"trade_date": "signal_date", "index_code": "industry"}
    )
    connection = duckdb.connect()
    connection.read_parquet([str(path) for path in label_paths]).create_view("events")
    market_paths, industry_paths, double5_paths = [], [], []
    try:
        coverage_row = connection.sql("""SELECT count(*) AS events,
            sum(CAST(industry IS NOT NULL AND industry <> '' AS INTEGER)) AS with_industry,
            sum(CAST(industry IS NULL OR industry = '' AS INTEGER)) AS missing_industry
            FROM events WHERE period <> 'purged'""").fetchone()
        coverage = dict(zip(("events", "with_industry", "missing_industry"), map(int, coverage_row)))
        for year in range(start_year, end_year + 1):
            targets = [cache / f"market-panel-{year}.parquet",
                       cache / f"industry-panel-{year}.parquet",
                       cache / f"double5-panel-{year}.parquet"]
            market_paths.append(targets[0]); industry_paths.append(targets[1]); double5_paths.append(targets[2])
            if all(path.exists() for path in targets):
                continue
            events = connection.execute(
                """SELECT signal_date, ts_code, industry, status, entered,
                   net_return_pct, adjustment_changed, B, raw_hit,
                   volatility, liquidity, period
                   FROM events WHERE year(signal_date)=? AND period <> 'purged'
                   ORDER BY signal_date, ts_code""", [year]
            ).df()
            if events.empty:
                for path in targets:
                    _atomic_parquet(pd.DataFrame(), path)
                continue
            market_panel = build_market_day_panel(events).merge(
                market_context, on="signal_date", how="left", validate="one_to_one"
            )
            industry_panel, audit = build_industry_day_panel(events)
            industry_panel = industry_panel.merge(
                industry_context, on=["signal_date", "industry"], how="left", validate="one_to_one"
            )
            double5_panel = attach_stratum_controls(events)
            double5_panel = double5_panel.merge(
                market_context, on="signal_date", how="left", validate="many_to_one"
            ).merge(
                industry_context, on=["signal_date", "industry"], how="left", validate="many_to_one"
            )
            for frame, path in zip((market_panel, industry_panel, double5_panel), targets):
                _atomic_parquet(frame, path)
            print(json.dumps({"stage": "panels", "year": year, "events": len(events)}, ensure_ascii=False), flush=True)
    finally:
        connection.close()
    return market_paths, industry_paths, double5_paths, coverage


def run_study(config: StudyConfig) -> dict[str, pd.DataFrame]:
    d0, label_paths = load_d0_inputs(config.d0_manifest)
    args = d0["arguments"]
    start, end = date.fromisoformat(args["start"]), date.fromisoformat(args["end"])
    repo = QuantRepository(config.database, read_only=True)
    try:
        calendar = pd.DatetimeIndex(repo.load_trade_dates(start, end))
        market, industry = _load_context(repo, start, end, d0)
    finally:
        repo.close()
    panel_code = [Path(__file__).with_name("context_factor_catalog.py"),
                  Path(__file__).with_name("context_factor_panels.py")]
    panel_signature = _file_hash(panel_code, {
        "study": STUDY_VERSION, "d0": d0["signature"],
        "context": sorted(market.data_signature.unique()),
        "builder": inspect.getsource(_build_panel_cache),
    })
    cache = config.cache_dir / panel_signature[:20]
    config.output.mkdir(parents=True, exist_ok=True)
    manifest = {
        "version": STUDY_VERSION, "status": "running", "config": {k: str(v) if isinstance(v, Path) else v for k, v in asdict(config).items()},
        "d0_signature": d0["signature"], "d0_label_code_signature": d0["label_code_signature"],
        "panel_signature": panel_signature, "panel_cache": str(cache.resolve()),
        "market_data_signatures": sorted(market.data_signature.unique()),
        "industry_data_signatures": sorted(industry.data_signature.unique()),
        "factor_ids": [factor.factor_id for factor in FACTORS],
        "primary_horizon": 20, "hypothesis_status": "retrospective; all periods have been examined",
    }
    manifest_path = config.output / "manifest.json"
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    market_paths, industry_paths, double5_paths, coverage = _build_panel_cache(
        label_paths, market, industry, cache, start.year, end.year
    )
    market_panel = pd.concat([pd.read_parquet(path) for path in market_paths if path.stat().st_size], ignore_index=True)
    industry_panel = pd.concat([pd.read_parquet(path) for path in industry_paths if path.stat().st_size], ignore_index=True)
    double5_panel = pd.concat([pd.read_parquet(path) for path in double5_paths if path.stat().st_size], ignore_index=True)
    outputs = run_analysis(
        market_panel, industry_panel, double5_panel,
        calendars=_period_calendars(calendar), output=config.output,
        samples=config.bootstrap_samples, seed=config.seed,
    )
    audit = {
        **validate_outputs(outputs), **coverage,
        "market_panel_rows": len(market_panel), "industry_panel_rows": len(industry_panel),
        "double5_rows": len(double5_panel),
    }
    pd.DataFrame(
        [{"metric": key, "value": value} for key, value in audit.items() if key != "passed"]
    ).to_csv(config.output / "coverage.csv", index=False)
    (config.output / "audit.json").write_text(json.dumps(audit, ensure_ascii=False, indent=2), encoding="utf-8")
    if not audit["passed"]:
        raise AssertionError("D2 output audit failed")
    report_code = [Path(__file__), Path(__file__).with_name("context_factor_statistics.py")]
    manifest.update(status="complete", report_signature=_file_hash(report_code, {"panel": panel_signature}),
                    panel_files=len(market_paths) + len(industry_paths) + len(double5_paths))
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"stage": "complete", "output": str(config.output.resolve())}, ensure_ascii=False), flush=True)
    return outputs


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", required=True, type=Path)
    parser.add_argument("--d0-manifest", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--cache-dir", required=True, type=Path)
    parser.add_argument("--bootstrap-samples", type=int, default=1000)
    parser.add_argument("--seed", type=int, default=7)
    values = parser.parse_args()
    if values.bootstrap_samples < 1:
        parser.error("bootstrap-samples must be positive")
    run_study(StudyConfig(values.db, values.d0_manifest, values.output, values.cache_dir,
                          values.bootstrap_samples, values.seed))


if __name__ == "__main__":
    main()
