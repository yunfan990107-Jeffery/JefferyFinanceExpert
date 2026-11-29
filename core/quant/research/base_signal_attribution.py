"""D5 attribution of B1 and brick base signals against matched controls."""
from __future__ import annotations

import argparse
from dataclasses import asdict, dataclass
import hashlib
from pathlib import Path
import json

import duckdb
import numpy as np
import pandas as pd

from core.quant.research.calendar_statistics import calendar_bootstrap, holm_adjust
from core.quant.data.repository import QuantRepository
from core.quant.research.context_factor_study import load_d0_inputs
from core.quant.research.signal_quality_statistics import summarize_signal_group


SIGNAL_IDS = ("b1_v2", "brick_strong")
STUDY_VERSION = "base-signal-attribution.d5.v1"


@dataclass(frozen=True)
class StudyConfig:
    database: Path
    d0_manifest: Path
    b1_cache: Path
    brick_cache: Path
    output: Path
    cache_dir: Path
    bootstrap_samples: int = 1000
    seed: int = 7


def _sql_path(path: Path) -> str:
    return str(Path(path).resolve()).replace("\\", "/").replace("'", "''")


def select_nonoverlapping(frame: pd.DataFrame) -> pd.DataFrame:
    required = {"signal_id", "ts_code", "signal_date", "entered", "exit_date"}
    missing = required.difference(frame.columns)
    if missing:
        raise ValueError(f"missing nonoverlap columns: {sorted(missing)}")
    result = frame.copy()
    result["signal_date"] = pd.to_datetime(result.signal_date)
    result["exit_date"] = pd.to_datetime(result.exit_date, errors="coerce")
    result = result.sort_values(
        ["signal_id", "ts_code", "signal_date"], kind="stable"
    ).reset_index(drop=True)
    selected = np.zeros(len(result), dtype=bool)
    for _, positions in result.groupby(["signal_id", "ts_code"], sort=False).indices.items():
        blocked_until = pd.Timestamp.min
        for position in positions:
            row = result.iloc[position]
            if row.signal_date < blocked_until:
                continue
            selected[position] = True
            if bool(row.entered):
                blocked_until = (
                    row.exit_date if pd.notna(row.exit_date) else pd.Timestamp.max
                )
    result["selected"] = selected
    return result


def load_raw_signal_events(
    connection: duckdb.DuckDBPyConnection,
    *,
    label_path: Path,
    b1_path: Path,
    brick_path: Path,
) -> pd.DataFrame:
    labels = _sql_path(label_path)
    b1 = _sql_path(b1_path)
    brick = _sql_path(brick_path)
    return connection.execute(f"""
        WITH events AS (
            SELECT * FROM read_parquet('{labels}')
        ), b1_hits AS (
            SELECT ts_code, trade_date AS signal_date
            FROM read_parquet('{b1}') WHERE entry_hit
        ), brick_hits AS (
            SELECT ts_code, trade_date AS signal_date
            FROM read_parquet('{brick}') WHERE strong_entry_signal
        )
        SELECT 'b1_v2' AS signal_id, e.*
        FROM events e JOIN b1_hits h USING (ts_code, signal_date)
        UNION ALL BY NAME
        SELECT 'brick_strong' AS signal_id, e.*
        FROM events e JOIN brick_hits h USING (ts_code, signal_date)
        ORDER BY signal_id, ts_code, signal_date
    """).df()


def build_year_panel(
    connection: duckdb.DuckDBPyConnection,
    *,
    label_path: Path,
    b1_path: Path,
    brick_path: Path,
    selected: pd.DataFrame,
    year: int,
    database_alias: str = "q",
) -> pd.DataFrame:
    required = {"signal_id", "ts_code", "signal_date"}
    missing = required.difference(selected.columns)
    if missing:
        raise ValueError(f"missing selected signal columns: {sorted(missing)}")
    selected_year = selected.loc[
        pd.to_datetime(selected.signal_date).dt.year.eq(year),
        ["signal_id", "ts_code", "signal_date"],
    ].copy()
    connection.register("d5_selected", selected_year)
    labels = _sql_path(label_path)
    b1 = _sql_path(b1_path)
    brick = _sql_path(brick_path)
    try:
        return connection.execute(f"""
            WITH base AS (
                SELECT e.*,
                       CASE WHEN e.status='closed' THEN e.net_return_pct END AS complete,
                       CASE WHEN e.status='closed' THEN e.net_return_pct
                            WHEN e.entered THEN -100.0 ELSE 0.0 END AS stress,
                       d.total_mv
                FROM read_parquet('{labels}') e
                LEFT JOIN {database_alias}.raw_daily_basic d
                  ON e.ts_code=d.ts_code AND CAST(e.signal_date AS DATE)=d.trade_date
                WHERE year(e.signal_date)={int(year)}
            ), ranked AS (
                SELECT *,
                       rank() OVER (PARTITION BY signal_date ORDER BY total_mv) AS mv_rank,
                       count(*) OVER (PARTITION BY signal_date, total_mv) AS mv_ties,
                       count(total_mv) OVER (PARTITION BY signal_date) AS mv_count,
                       rank() OVER (PARTITION BY signal_date ORDER BY liquidity) AS liq_rank,
                       count(*) OVER (PARTITION BY signal_date, liquidity) AS liq_ties,
                       count(liquidity) OVER (PARTITION BY signal_date) AS liq_count
                FROM base
            ), strata AS (
                SELECT *,
                       CAST(ceil(((mv_rank+(mv_ties-1)/2.0)/nullif(mv_count,0))*3) AS INTEGER) AS size_tercile,
                       CAST(ceil(((liq_rank+(liq_ties-1)/2.0)/nullif(liq_count,0))*3) AS INTEGER) AS liquidity_tercile
                FROM ranked
            ), b1_hits AS (
                SELECT ts_code, trade_date AS signal_date
                FROM read_parquet('{b1}') WHERE entry_hit AND year(trade_date)={int(year)}
            ), brick_hits AS (
                SELECT ts_code, trade_date AS signal_date
                FROM read_parquet('{brick}') WHERE strong_entry_signal AND year(trade_date)={int(year)}
            ), flagged AS (
                SELECT s.*, b.ts_code IS NOT NULL AS b1_hit,
                       r.ts_code IS NOT NULL AS brick_hit
                FROM strata s
                LEFT JOIN b1_hits b USING (ts_code, signal_date)
                LEFT JOIN brick_hits r USING (ts_code, signal_date)
            ), controls AS (
                SELECT 'b1_v2' AS signal_id, signal_date, industry, size_tercile, liquidity_tercile,
                       avg(complete) AS matched_control_mean,
                       avg(stress) AS matched_control_stress_mean,
                       count(complete) AS matched_control_count
                FROM flagged WHERE NOT b1_hit GROUP BY ALL
                UNION ALL
                SELECT 'brick_strong' AS signal_id, signal_date, industry, size_tercile, liquidity_tercile,
                       avg(complete), avg(stress), count(complete)
                FROM flagged WHERE NOT brick_hit GROUP BY ALL
            ), chosen AS (
                SELECT x.signal_id, f.*
                FROM d5_selected x
                JOIN flagged f USING (ts_code, signal_date)
            )
            SELECT c.*,
                   m.matched_control_mean,
                   m.matched_control_stress_mean,
                   coalesce(m.matched_control_count,0) AS matched_control_count,
                   c.complete-m.matched_control_mean AS matched_excess,
                   c.stress-m.matched_control_stress_mean AS matched_stress_excess
            FROM chosen c
            LEFT JOIN controls m
              ON c.signal_id=m.signal_id AND c.signal_date=m.signal_date
             AND c.industry IS NOT DISTINCT FROM m.industry
             AND c.size_tercile=m.size_tercile
             AND c.liquidity_tercile=m.liquidity_tercile
            ORDER BY c.signal_id, c.signal_date, c.ts_code
        """).df()
    finally:
        connection.unregister("d5_selected")


def _analysis_tables(
    panel: pd.DataFrame,
    calendar,
    *,
    samples: int,
    seed: int,
) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    frame = panel.copy()
    frame["signal_date"] = pd.to_datetime(frame.signal_date)
    frame = frame.loc[frame.period.ne("purged") & frame.signal_date.dt.year.ge(2021)]
    metric_rows, comparison_rows, yearly_rows, daily_rows = [], [], [], []
    outcome_pairs = (
        ("complete", "matched_excess"),
        ("stress", "matched_stress_excess"),
    )
    for signal_id, group in frame.groupby("signal_id"):
        for outcome, excess in outcome_pairs:
            metric_rows.append({
                "signal_id": signal_id,
                "outcome": outcome,
                **summarize_signal_group(group, outcome),
                "matched_observations": int(pd.to_numeric(group[excess], errors="coerce").notna().sum()),
                "matching_coverage": float(pd.to_numeric(group[excess], errors="coerce").notna().mean()),
            })
            daily = pd.to_numeric(group[excess], errors="coerce").groupby(group.signal_date).mean().dropna()
            yearly = daily.groupby(daily.index.year).mean()
            for year, estimate in yearly.items():
                yearly_rows.append({
                    "signal_id": signal_id,
                    "outcome": outcome,
                    "year": int(year),
                    "estimate": float(estimate),
                })
            for when, effect in daily.items():
                daily_rows.append({
                    "signal_id": signal_id,
                    "outcome": outcome,
                    "signal_date": when,
                    "effect": effect,
                })
            for block_length in (20, 40):
                result = calendar_bootstrap(
                    daily,
                    pd.DatetimeIndex(calendar),
                    samples=samples,
                    seed=seed,
                    block_length=block_length,
                )
                comparison_rows.append({
                    "signal_id": signal_id,
                    "outcome": outcome,
                    "positive_years": int(yearly.gt(0).sum()),
                    "total_years": int(len(yearly)),
                    **result,
                })
    comparisons = pd.DataFrame(comparison_rows)
    primary = comparisons.outcome.eq("complete") & comparisons.requested_block_length.eq(20)
    comparisons["p_holm"] = np.nan
    comparisons.loc[primary, "p_holm"] = holm_adjust(
        comparisons.loc[primary, "p_centered"].tolist()
    )
    return pd.DataFrame(metric_rows), comparisons, pd.DataFrame(yearly_rows), pd.DataFrame(daily_rows)


def _candidate_cards(
    metrics: pd.DataFrame,
    comparisons: pd.DataFrame,
    yearly: pd.DataFrame,
) -> pd.DataFrame:
    rows = []
    for signal_id in SIGNAL_IDS:
        metric = metrics.loc[
            metrics.signal_id.eq(signal_id) & metrics.outcome.eq("complete")
        ].iloc[0]
        primary = comparisons.loc[
            comparisons.signal_id.eq(signal_id)
            & comparisons.outcome.eq("complete")
            & comparisons.requested_block_length.eq(20)
        ].iloc[0]
        sensitivity = comparisons.loc[
            comparisons.signal_id.eq(signal_id)
            & comparisons.outcome.eq("complete")
            & comparisons.requested_block_length.eq(40)
        ].iloc[0]
        annual = yearly.loc[
            yearly.signal_id.eq(signal_id) & yearly.outcome.eq("complete"), "estimate"
        ]
        drop_best = float((annual.sum() - annual.max()) / (len(annual) - 1)) if len(annual) > 1 else np.nan
        gates = {
            "absolute_return_gate": float(metric.average) > 0.50,
            "profit_factor_gate": float(metric.profit_factor) > 1.10,
            "matched_effect_gate": float(primary.estimate) > 0.20,
            "interval_gate": float(primary.lower) > 0,
            "holm_gate": float(primary.p_holm) < 0.05,
            "year_gate": int(primary.positive_years) >= 4 and int(primary.total_years) >= 6,
            "drop_best_gate": np.isfinite(drop_best) and drop_best > 0,
            "block40_gate": float(sensitivity.lower) >= -0.10,
        }
        rows.append({
            "signal_id": signal_id,
            "classification": "base_selected" if all(gates.values()) else (
                "watch" if float(primary.estimate) > 0 else "rejected"
            ),
            "average_return_pct": metric.average,
            "win_rate": metric.win_rate,
            "profit_factor": metric.profit_factor,
            "matching_coverage": metric.matching_coverage,
            "matched_effect_pct_points": primary.estimate,
            "lower": primary.lower,
            "upper": primary.upper,
            "p_holm": primary.p_holm,
            "positive_years": primary.positive_years,
            "total_years": primary.total_years,
            "drop_best_effect": drop_best,
            **gates,
        })
    return pd.DataFrame(rows)


def run_analysis(
    panel: pd.DataFrame,
    *,
    calendar,
    output: Path,
    samples: int = 1000,
    seed: int = 7,
) -> dict:
    required = {
        "signal_id", "ts_code", "signal_date", "period", "complete", "stress",
        "matched_excess", "matched_stress_excess", "matched_control_count",
    }
    missing = required.difference(panel.columns)
    if missing:
        raise ValueError(f"missing D5 analysis columns: {sorted(missing)}")
    metrics, comparisons, yearly, daily = _analysis_tables(
        panel, calendar, samples=samples, seed=seed
    )
    cards = _candidate_cards(metrics, comparisons, yearly)
    duplicates = int(panel[["signal_id", "signal_date", "ts_code"]].duplicated().sum())
    complete_years = {
        signal_id: set(group.year.astype(int))
        for signal_id, group in yearly.loc[yearly.outcome.eq("complete")].groupby("signal_id")
    }
    expected_years = set(range(2021, 2027))
    audit = {
        "passed": bool(
            set(cards.signal_id) == set(SIGNAL_IDS)
            and duplicates == 0
            and all(years == expected_years for years in complete_years.values())
        ),
        "panel_rows": int(len(panel)),
        "duplicate_events": duplicates,
        "test_years": sorted(expected_years),
        "signals_with_complete_years": int(sum(years == expected_years for years in complete_years.values())),
    }
    outputs = {
        "metrics": metrics,
        "comparisons": comparisons,
        "yearly": yearly,
        "paired_daily": daily,
        "cards": cards,
        "audit": audit,
    }
    target = Path(output)
    target.mkdir(parents=True, exist_ok=True)
    for name, value in outputs.items():
        if isinstance(value, pd.DataFrame):
            value.to_csv(target / f"{name}.csv", index=False)
    (target / "audit.json").write_text(
        json.dumps(audit, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    if not audit["passed"]:
        raise AssertionError("D5 output audit failed")
    return outputs


def _file_hash(path: Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as source:
        while chunk := source.read(1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


def _cache_signature(config: StudyConfig, d0: dict, factor_hashes: dict) -> str:
    payload = {
        "version": STUDY_VERSION,
        "d0": d0["signature"],
        "factor_hashes": factor_hashes,
    }
    digest = hashlib.sha256(json.dumps(payload, sort_keys=True).encode())
    digest.update(Path(__file__).read_bytes())
    return digest.hexdigest()


def _load_or_build_panel(
    config: StudyConfig,
    d0: dict,
    factor_hashes: dict,
) -> tuple[pd.DataFrame, Path, dict]:
    signature = _cache_signature(config, d0, factor_hashes)
    cache = config.cache_dir / signature[:20]
    cache.mkdir(parents=True, exist_ok=True)
    selected_path = cache / "selected-signals.parquet"
    label_glob = Path(d0["cache"]) / "batch-*.parquet"
    connection = duckdb.connect()
    database = _sql_path(config.database)
    connection.execute(f"ATTACH '{database}' AS q (READ_ONLY)")
    try:
        if selected_path.exists():
            selected = pd.read_parquet(selected_path)
        else:
            raw = load_raw_signal_events(
                connection,
                label_path=label_glob,
                b1_path=config.b1_cache,
                brick_path=config.brick_cache,
            )
            selected = select_nonoverlapping(raw)
            selected = selected.loc[selected.selected].copy()
            temporary = selected_path.with_suffix(".tmp.parquet")
            selected.to_parquet(temporary, index=False)
            temporary.replace(selected_path)
            print(json.dumps({
                "stage": "selected",
                "raw_rows": len(raw),
                "selected_rows": len(selected),
            }, ensure_ascii=False), flush=True)
        targets = [cache / f"panel-{year}.parquet" for year in range(2016, 2027)]
        for year, target in zip(range(2016, 2027), targets):
            if target.exists():
                continue
            panel = build_year_panel(
                connection,
                label_path=label_glob,
                b1_path=config.b1_cache,
                brick_path=config.brick_cache,
                selected=selected,
                year=year,
            )
            temporary = target.with_suffix(".tmp.parquet")
            panel.to_parquet(temporary, index=False)
            temporary.replace(target)
            print(json.dumps({"stage": "panel", "year": year, "rows": len(panel)}, ensure_ascii=False), flush=True)
    finally:
        connection.close()
    counts = {
        signal_id: int(count)
        for signal_id, count in selected.groupby("signal_id").size().items()
    }
    panel = pd.concat([pd.read_parquet(path) for path in targets], ignore_index=True)
    return panel, cache, counts


def run_study(config: StudyConfig) -> dict:
    d0, _ = load_d0_inputs(config.d0_manifest)
    factor_hashes = {
        "b1_v2": _file_hash(config.b1_cache),
        "brick_strong": _file_hash(config.brick_cache),
    }
    panel, cache, counts = _load_or_build_panel(config, d0, factor_hashes)
    repo = QuantRepository(config.database, read_only=True)
    try:
        calendar = pd.DatetimeIndex(repo.load_trade_dates(
            pd.Timestamp("2021-01-01").date(), pd.Timestamp("2026-08-27").date()
        ))
    finally:
        repo.close()
    config.output.mkdir(parents=True, exist_ok=True)
    manifest_path = config.output / "manifest.json"
    manifest = {
        "version": STUDY_VERSION,
        "status": "running",
        "config": {
            key: str(value) if isinstance(value, Path) else value
            for key, value in asdict(config).items()
        },
        "d0_signature": d0["signature"],
        "factor_hashes": factor_hashes,
        "cache": str(cache.resolve()),
        "selected_counts": counts,
        "evidence_status": "retrospective; all historical periods have been examined",
    }
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    outputs = run_analysis(
        panel,
        calendar=calendar,
        output=config.output,
        samples=config.bootstrap_samples,
        seed=config.seed,
    )
    selected_ids = outputs["cards"].loc[
        outputs["cards"].classification.eq("base_selected"), "signal_id"
    ].tolist()
    manifest.update({
        "status": "complete",
        "audit": outputs["audit"],
        "base_selected_signals": selected_ids,
        "next_stage": "signal_quality_discovery" if selected_ids else "redefine_base_signal_or_pivot",
    })
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"stage": "complete", "selected": selected_ids}, ensure_ascii=False), flush=True)
    return outputs


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", required=True, type=Path)
    parser.add_argument("--d0-manifest", required=True, type=Path)
    parser.add_argument("--b1-cache", required=True, type=Path)
    parser.add_argument("--brick-cache", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--cache-dir", required=True, type=Path)
    parser.add_argument("--bootstrap-samples", type=int, default=1000)
    parser.add_argument("--seed", type=int, default=7)
    values = parser.parse_args()
    run_study(StudyConfig(
        values.db,
        values.d0_manifest,
        values.b1_cache,
        values.brick_cache,
        values.output,
        values.cache_dir,
        values.bootstrap_samples,
        values.seed,
    ))


if __name__ == "__main__":
    main()
