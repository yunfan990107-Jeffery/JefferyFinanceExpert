"""D13 point-in-time low-PB value-trap filter census."""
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
from core.quant.research.factor_census_study import (
    build_candidate_cards,
    year_factor_metrics,
)
from core.quant.research.financial_point_in_time import FINANCIAL_SNAPSHOT_SQL


EXPECTED_DIRECTIONS = {
    "book_positive_profit": 1,
    "book_positive_cash": 1,
    "book_positive_growth": 1,
    "book_quality_all": 1,
}
VALUE_TRAP_FACTORS = tuple(
    CensusFactor(factor_id, factor_id, "value_quality", minimum_coverage=0.20)
    for factor_id in EXPECTED_DIRECTIONS
)
QUALITY_COLUMNS = ("q_dt_roe", "q_ocf_to_sales", "q_netprofit_yoy")
MAX_FINANCIAL_AGE_DAYS = 550
STUDY_VERSION = "value-trap-filter-census.d13.v1"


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
    return (1.0 / numeric.where(numeric.gt(0))).replace(
        [np.inf, -np.inf], np.nan
    )


def build_value_trap_year_panel(
    database: str | Path,
    d6_panel_path: str | Path,
    year: int,
) -> pd.DataFrame:
    """Attach same-day PB and filings known before the signal close."""
    connection = duckdb.connect(str(database), read_only=True)
    try:
        result = connection.execute(
            f"""
            SELECT
                p.*,
                v.pb,
                f.ann_date AS financial_ann_date,
                date_diff('day', f.ann_date, CAST(p.trade_date AS DATE))
                    AS financial_age_days,
                f.q_dt_roe,
                f.q_ocf_to_sales,
                f.q_netprofit_yoy
            FROM read_parquet(?) p
            LEFT JOIN raw_daily_valuation v
              ON p.ts_code = v.ts_code
             AND CAST(p.trade_date AS DATE) = v.trade_date
            ASOF LEFT JOIN {FINANCIAL_SNAPSHOT_SQL} f
              ON p.ts_code = f.ts_code
             AND CAST(p.trade_date AS DATE) > f.ann_date
            ORDER BY p.trade_date, p.ts_code
            """,
            [str(d6_panel_path)],
        ).df()
    finally:
        connection.close()
    result["trade_date"] = pd.to_datetime(result["trade_date"])
    book_yield = _positive_inverse(result["pb"])
    quality = {
        column: pd.to_numeric(result[column], errors="coerce")
        for column in QUALITY_COLUMNS
    }
    stale = pd.to_numeric(
        result["financial_age_days"], errors="coerce"
    ).gt(MAX_FINANCIAL_AGE_DAYS)
    for values in quality.values():
        values.loc[stale] = np.nan
    result["book_positive_profit"] = book_yield.where(
        quality["q_dt_roe"].gt(0)
    )
    result["book_positive_cash"] = book_yield.where(
        quality["q_ocf_to_sales"].gt(0)
    )
    result["book_positive_growth"] = book_yield.where(
        quality["q_netprofit_yoy"].gt(0)
    )
    all_positive = pd.concat(quality, axis=1).gt(0).all(axis=1)
    result["book_quality_all"] = book_yield.where(all_positive)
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
        raise ValueError(f"missing value-trap card columns: {sorted(missing)}")
    result = cards.copy()
    expected = result.factor_id.map(EXPECTED_DIRECTIONS)
    if expected.isna().any():
        raise ValueError("unknown value-trap factor")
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


def _input_signature(database: Path) -> dict[str, object]:
    connection = duckdb.connect(str(database), read_only=True)
    try:
        valuation = connection.execute(
            "SELECT COUNT(*), MIN(trade_date), MAX(trade_date) "
            "FROM raw_daily_valuation"
        ).fetchone()
        financial = connection.execute(
            "SELECT COUNT(*), MIN(ann_date), MAX(ann_date) "
            "FROM raw_fina_indicator"
        ).fetchone()
    finally:
        connection.close()
    return {
        "valuation_rows": int(valuation[0]),
        "valuation_minimum_date": str(valuation[1]),
        "valuation_maximum_date": str(valuation[2]),
        "financial_rows": int(financial[0]),
        "financial_minimum_announcement": str(financial[1]),
        "financial_maximum_announcement": str(financial[2]),
    }


def _yearly_summary(daily: pd.DataFrame) -> pd.DataFrame:
    work = daily.loc[
        daily.metric.isin(["main_spread", "strict_spread"])
    ].copy()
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
    inputs = _input_signature(config.database)
    if not inputs["valuation_rows"] or not inputs["financial_rows"]:
        raise ValueError("valuation and financial inputs must be nonempty")
    signature_payload = {
        "version": STUDY_VERSION,
        "d6": d6["signature"],
        "inputs": inputs,
        "max_financial_age_days": MAX_FINANCIAL_AGE_DAYS,
        "code": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
    }
    signature = hashlib.sha256(
        json.dumps(signature_payload, sort_keys=True).encode()
    ).hexdigest()
    cache = config.cache_dir / signature[:20]
    cache.mkdir(parents=True, exist_ok=True)
    config.output.mkdir(parents=True, exist_ok=True)
    manifest_path = config.output / "manifest.json"
    manifest: dict[str, object] = {
        "version": STUDY_VERSION,
        "status": "running",
        "signature": signature,
        "config": {
            key: str(value) if isinstance(value, Path) else value
            for key, value in asdict(config).items()
        },
        "inputs": signature_payload,
        "cache": str(cache.resolve()),
        "factors": list(EXPECTED_DIRECTIONS),
        "expected_directions": EXPECTED_DIRECTIONS,
        "availability_rule": "same-day PB; trade_date > financial ann_date",
        "evidence_status": (
            "retrospective walk-forward; historical periods have been examined"
        ),
    }
    manifest_path.write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
    )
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
            panel = build_value_trap_year_panel(
                config.database, d6_cache / f"panel-{year}.parquet", year
            )
            daily, coverage = year_factor_metrics(
                panel, factors=VALUE_TRAP_FACTORS
            )
            coverage["year"] = year
            panel_rows[str(year)] = int(len(panel))
            _atomic_parquet(daily, daily_path)
            _atomic_parquet(coverage, coverage_path)
            print(json.dumps({
                "stage": "year", "year": year,
                "panel_rows": len(panel), "daily_rows": len(daily),
            }, ensure_ascii=False), flush=True)
        if "year" not in coverage:
            coverage["year"] = year
        daily_parts.append(daily)
        coverage_parts.append(coverage)
    daily = pd.concat(daily_parts, ignore_index=True)
    coverage = pd.concat(coverage_parts, ignore_index=True)
    repository = QuantRepository(config.database, read_only=True)
    try:
        calendar = pd.DatetimeIndex(repository.load_trade_dates(
            pd.Timestamp("2016-01-01").date(),
            pd.Timestamp("2026-08-27").date(),
        ))
    finally:
        repository.close()
    cards, bootstrap = build_candidate_cards(
        daily, coverage, calendar=calendar, factors=VALUE_TRAP_FACTORS,
        samples=config.bootstrap_samples, seed=config.seed,
    )
    cards = enforce_preregistered_directions(cards)
    yearly = _yearly_summary(daily)
    for name, frame in (
        ("candidate_cards", cards), ("daily", daily),
        ("coverage", coverage), ("bootstrap", bootstrap),
        ("yearly", yearly),
    ):
        frame.to_csv(config.output / f"{name}.csv", index=False)
    duplicates = int(
        daily[["factor_id", "trade_date", "metric"]].duplicated().sum()
    )
    confirmed = cards.loc[
        cards.classification.eq("confirmed"), "factor_id"
    ].tolist()
    audit = {
        "passed": bool(
            set(cards.factor_id) == set(EXPECTED_DIRECTIONS)
            and len(cards) == len(EXPECTED_DIRECTIONS)
            and duplicates == 0
            and all(rows > 0 for rows in panel_rows.values())
        ),
        "factor_count": int(len(cards)),
        "daily_rows": int(len(daily)),
        "duplicate_daily_metrics": duplicates,
        "panel_rows": panel_rows,
        "confirmed_factors": confirmed,
    }
    (config.output / "audit.json").write_text(
        json.dumps(audit, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    if not audit["passed"]:
        raise AssertionError("D13 output audit failed")
    manifest.update({
        "status": "complete", "audit": audit,
        "confirmed_factors": confirmed,
        "next_stage": "portfolio_and_signal_transfer" if confirmed
        else "new_information_family",
    })
    manifest_path.write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(json.dumps({"stage": "complete", "confirmed": confirmed}, ensure_ascii=False), flush=True)
    return {
        "cards": cards, "daily": daily, "coverage": coverage,
        "bootstrap": bootstrap, "yearly": yearly, "audit": audit,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", required=True, type=Path)
    parser.add_argument("--d6-manifest", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--cache-dir", required=True, type=Path)
    parser.add_argument("--bootstrap-samples", type=int, default=1000)
    parser.add_argument("--seed", type=int, default=7)
    values = parser.parse_args()
    run_study(StudyConfig(
        database=values.db, d6_manifest=values.d6_manifest,
        output=values.output, cache_dir=values.cache_dir,
        bootstrap_samples=values.bootstrap_samples, seed=values.seed,
    ))


if __name__ == "__main__":
    main()
