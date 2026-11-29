"""D11 daily point-in-time valuation factor census."""
from __future__ import annotations

import argparse
from dataclasses import asdict, dataclass
import hashlib
import json
from pathlib import Path

import duckdb
import numpy as np
import pandas as pd

from core.quant.data.repository import QuantRepository
from core.quant.research.factor_census_catalog import CensusFactor
from core.quant.research.factor_census_study import build_candidate_cards, year_factor_metrics


EXPECTED_DIRECTIONS = {
    "earnings_yield": 1,
    "book_yield": 1,
    "sales_yield": 1,
    "dividend_yield": 1,
}
VALUATION_FACTORS = tuple(
    CensusFactor(factor_id, factor_id, "valuation", minimum_coverage=0.40)
    for factor_id in EXPECTED_DIRECTIONS
)
STUDY_VERSION = "valuation-factor-census.d11.v1"


@dataclass(frozen=True)
class StudyConfig:
    database: Path
    d6_manifest: Path
    output: Path
    cache_dir: Path
    bootstrap_samples: int = 1000
    seed: int = 7


def _positive_inverse(series: pd.Series) -> pd.Series:
    numeric = pd.to_numeric(series, errors="coerce")
    return (1.0 / numeric.where(numeric.gt(0))).replace([np.inf, -np.inf], np.nan)


def build_valuation_year_panel(
    database: str | Path, d6_panel_path: str | Path, year: int
) -> pd.DataFrame:
    connection = duckdb.connect(str(database), read_only=True)
    try:
        result = connection.execute(
            """
            SELECT p.*, v.pe_ttm, v.pb, v.ps_ttm, v.dv_ttm
            FROM read_parquet(?) p
            LEFT JOIN raw_daily_valuation v
              ON p.ts_code = v.ts_code
             AND CAST(p.trade_date AS DATE) = v.trade_date
            ORDER BY p.trade_date, p.ts_code
            """,
            [str(d6_panel_path)],
        ).df()
    finally:
        connection.close()
    result["trade_date"] = pd.to_datetime(result.trade_date)
    result["earnings_yield"] = _positive_inverse(result.pe_ttm)
    result["book_yield"] = _positive_inverse(result.pb)
    result["sales_yield"] = _positive_inverse(result.ps_ttm)
    result["dividend_yield"] = pd.to_numeric(result.dv_ttm, errors="coerce")
    if not result.empty and not result.trade_date.dt.year.eq(year).all():
        raise ValueError(f"D6 panel contains rows outside {year}")
    return result


def enforce_preregistered_directions(cards: pd.DataFrame) -> pd.DataFrame:
    required = {
        "factor_id", "direction", "all_discovery_gates",
        "all_confirmation_gates", "classification",
    }
    missing = required.difference(cards.columns)
    if missing:
        raise ValueError(f"missing valuation card columns: {sorted(missing)}")
    result = cards.copy()
    expected = result.factor_id.map(EXPECTED_DIRECTIONS)
    if expected.isna().any():
        raise ValueError("unknown valuation factor")
    result["expected_direction"] = expected.astype(int)
    result["preregistered_direction_gate"] = result.direction.eq(expected)
    rejected = ~result.preregistered_direction_gate
    result.loc[rejected, "all_discovery_gates"] = False
    result.loc[rejected, "all_confirmation_gates"] = False
    result.loc[rejected, "classification"] = "direction_rejected"
    return result


def _atomic_parquet(frame: pd.DataFrame, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".partial.parquet")
    frame.to_parquet(temporary, index=False, compression="zstd")
    temporary.replace(path)


def _signature(database: Path) -> dict[str, object]:
    connection = duckdb.connect(str(database), read_only=True)
    try:
        row = connection.execute(
            "SELECT COUNT(*), MIN(trade_date), MAX(trade_date) "
            "FROM raw_daily_valuation"
        ).fetchone()
    finally:
        connection.close()
    return {"rows": int(row[0]), "minimum_date": str(row[1]), "maximum_date": str(row[2])}


def _yearly_summary(daily: pd.DataFrame) -> pd.DataFrame:
    work = daily.loc[daily.metric.isin(["main_spread", "strict_spread"])].copy()
    work["year"] = pd.to_datetime(work.trade_date).dt.year
    return (
        work.groupby(["factor_id", "metric", "year"], as_index=False)
        .agg(value=("value", "mean"), dates=("value", "count"))
        .sort_values(["factor_id", "metric", "year"])
    )


def run_study(config: StudyConfig) -> dict[str, object]:
    d6 = json.loads(config.d6_manifest.read_text(encoding="utf-8"))
    if d6.get("status") != "complete" or not d6.get("audit", {}).get("passed"):
        raise ValueError("D6 manifest must be complete and audited")
    valuation = _signature(config.database)
    if valuation["rows"] == 0:
        raise ValueError("raw_daily_valuation is empty")
    signature_payload = {
        "version": STUDY_VERSION,
        "d6": d6["signature"],
        "valuation": valuation,
        "code": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
    }
    signature = hashlib.sha256(json.dumps(signature_payload, sort_keys=True).encode()).hexdigest()
    cache = config.cache_dir / signature[:20]
    cache.mkdir(parents=True, exist_ok=True)
    config.output.mkdir(parents=True, exist_ok=True)
    manifest_path = config.output / "manifest.json"
    manifest: dict[str, object] = {
        "version": STUDY_VERSION,
        "status": "running",
        "signature": signature,
        "config": {key: str(value) if isinstance(value, Path) else value for key, value in asdict(config).items()},
        "inputs": signature_payload,
        "cache": str(cache.resolve()),
        "factors": list(EXPECTED_DIRECTIONS),
        "expected_directions": EXPECTED_DIRECTIONS,
        "evidence_status": "retrospective walk-forward; historical periods have been examined",
    }
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    d6_cache = Path(d6["cache"])
    daily_parts: list[pd.DataFrame] = []
    coverage_parts: list[pd.DataFrame] = []
    panel_rows: dict[str, int] = {}
    for year in range(2016, 2027):
        daily_path = cache / f"daily-{year}.parquet"
        coverage_path = cache / f"coverage-{year}.parquet"
        if daily_path.exists() and coverage_path.exists():
            daily = pd.read_parquet(daily_path)
            coverage = pd.read_parquet(coverage_path)
            panel_rows[str(year)] = int(coverage.total_rows.max())
        else:
            panel = build_valuation_year_panel(
                config.database, d6_cache / f"panel-{year}.parquet", year
            )
            daily, coverage = year_factor_metrics(panel, factors=VALUATION_FACTORS)
            coverage["year"] = year
            panel_rows[str(year)] = int(len(panel))
            _atomic_parquet(daily, daily_path)
            _atomic_parquet(coverage, coverage_path)
            print(json.dumps({"stage": "year", "year": year, "panel_rows": len(panel), "daily_rows": len(daily)}, ensure_ascii=False), flush=True)
        if "year" not in coverage:
            coverage["year"] = year
        daily_parts.append(daily)
        coverage_parts.append(coverage)
    daily = pd.concat(daily_parts, ignore_index=True)
    coverage = pd.concat(coverage_parts, ignore_index=True)
    repository = QuantRepository(config.database, read_only=True)
    try:
        calendar = pd.DatetimeIndex(repository.load_trade_dates(pd.Timestamp("2016-01-01").date(), pd.Timestamp("2026-08-27").date()))
    finally:
        repository.close()
    cards, bootstrap = build_candidate_cards(
        daily, coverage, calendar=calendar, factors=VALUATION_FACTORS,
        samples=config.bootstrap_samples, seed=config.seed,
    )
    cards = enforce_preregistered_directions(cards)
    yearly = _yearly_summary(daily)
    for name, frame in (("candidate_cards", cards), ("daily", daily), ("coverage", coverage), ("bootstrap", bootstrap), ("yearly", yearly)):
        frame.to_csv(config.output / f"{name}.csv", index=False)
    duplicates = int(daily[["factor_id", "trade_date", "metric"]].duplicated().sum())
    confirmed = cards.loc[cards.classification.eq("confirmed"), "factor_id"].tolist()
    audit = {
        "passed": bool(set(cards.factor_id) == set(EXPECTED_DIRECTIONS) and len(cards) == len(EXPECTED_DIRECTIONS) and duplicates == 0 and all(rows > 0 for rows in panel_rows.values())),
        "factor_count": int(len(cards)),
        "daily_rows": int(len(daily)),
        "duplicate_daily_metrics": duplicates,
        "panel_rows": panel_rows,
        "confirmed_factors": confirmed,
    }
    (config.output / "audit.json").write_text(json.dumps(audit, ensure_ascii=False, indent=2), encoding="utf-8")
    if not audit["passed"]:
        raise AssertionError("D11 output audit failed")
    manifest.update({"status": "complete", "audit": audit, "confirmed_factors": confirmed, "next_stage": "signal_transfer" if confirmed else "new_information_family"})
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"stage": "complete", "confirmed": confirmed}, ensure_ascii=False), flush=True)
    return {"cards": cards, "daily": daily, "coverage": coverage, "bootstrap": bootstrap, "yearly": yearly, "audit": audit}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", required=True, type=Path)
    parser.add_argument("--d6-manifest", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--cache-dir", required=True, type=Path)
    parser.add_argument("--bootstrap-samples", type=int, default=1000)
    parser.add_argument("--seed", type=int, default=7)
    values = parser.parse_args()
    run_study(StudyConfig(database=values.db, d6_manifest=values.d6_manifest, output=values.output, cache_dir=values.cache_dir, bootstrap_samples=values.bootstrap_samples, seed=values.seed))


if __name__ == "__main__":
    main()
