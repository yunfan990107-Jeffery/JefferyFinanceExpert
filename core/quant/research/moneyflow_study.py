"""D9 order-size money-flow factor census."""
from __future__ import annotations

import argparse
from dataclasses import asdict, dataclass
import hashlib
import json
from pathlib import Path

import duckdb
import pandas as pd

from core.quant.data.repository import QuantRepository
from core.quant.research.factor_census_catalog import CensusFactor
from core.quant.research.factor_census_study import (
    build_candidate_cards,
    year_factor_metrics,
)
from core.quant.research.moneyflow_factors import (
    AMOUNT_COLUMNS,
    compute_moneyflow_factors,
)


EXPECTED_DIRECTIONS = {
    "large_imbalance_1": 1,
    "large_imbalance_3": 1,
    "large_imbalance_5": 1,
    "large_persistence_5": 1,
    "size_spread_1": 1,
    "size_spread_5": 1,
    "small_imbalance_5": -1,
}
MONEYFLOW_FACTORS = tuple(
    CensusFactor(factor_id, factor_id, "moneyflow", minimum_coverage=0.50)
    for factor_id in EXPECTED_DIRECTIONS
)
STUDY_VERSION = "moneyflow-factor-census.d9.v1"


@dataclass(frozen=True)
class StudyConfig:
    database: Path
    d6_manifest: Path
    output: Path
    cache_dir: Path
    bootstrap_samples: int = 1000
    seed: int = 7


def build_moneyflow_year_panel(
    database: str | Path,
    d6_panel_path: str | Path,
    year: int,
) -> pd.DataFrame:
    """Merge one year of D6 labels with flow factors using prior-only windows."""
    start = pd.Timestamp(year=year, month=1, day=1)
    end = pd.Timestamp(year=year, month=12, day=31)
    lookback = start - pd.Timedelta(days=30)
    connection = duckdb.connect(str(database), read_only=True)
    try:
        columns = ", ".join(["ts_code", "trade_date", *AMOUNT_COLUMNS])
        raw = connection.execute(
            f"SELECT {columns} FROM raw_moneyflow "
            "WHERE trade_date BETWEEN ? AND ? ORDER BY ts_code, trade_date",
            [lookback.date(), end.date()],
        ).df()
    finally:
        connection.close()
    factors = compute_moneyflow_factors(raw)
    factors = factors.loc[factors.trade_date.dt.year.eq(year)]
    labels = pd.read_parquet(
        d6_panel_path,
        columns=[
            "ts_code", "trade_date", "industry", "slot_return",
            "market_excess", "industry_excess", "strict_excess",
        ],
    )
    labels["trade_date"] = pd.to_datetime(labels.trade_date)
    result = labels.merge(
        factors,
        on=["ts_code", "trade_date"],
        how="left",
        validate="one_to_one",
    )
    return result.sort_values(
        ["trade_date", "ts_code"], kind="mergesort"
    ).reset_index(drop=True)


def enforce_preregistered_directions(cards: pd.DataFrame) -> pd.DataFrame:
    """Reject discoveries whose sign differs from the preregistered thesis."""
    required = {
        "factor_id", "direction", "all_discovery_gates",
        "all_confirmation_gates", "classification",
    }
    missing = required.difference(cards.columns)
    if missing:
        raise ValueError(f"missing moneyflow card columns: {sorted(missing)}")
    result = cards.copy()
    expected = result.factor_id.map(EXPECTED_DIRECTIONS)
    if expected.isna().any():
        unknown = result.loc[expected.isna(), "factor_id"].tolist()
        raise ValueError(f"unknown moneyflow factors: {unknown}")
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


def _moneyflow_signature(database: Path) -> dict[str, object]:
    connection = duckdb.connect(str(database), read_only=True)
    try:
        row = connection.execute(
            "SELECT COUNT(*), MIN(trade_date), MAX(trade_date), "
            "SUM(COALESCE(net_mf_amount, 0)) FROM raw_moneyflow"
        ).fetchone()
    finally:
        connection.close()
    return {
        "rows": int(row[0]),
        "minimum_date": str(row[1]),
        "maximum_date": str(row[2]),
        "net_amount_sum": float(row[3] or 0.0),
    }


def _yearly_summary(daily: pd.DataFrame) -> pd.DataFrame:
    work = daily.loc[daily.metric.isin(["main_spread", "strict_spread"])].copy()
    work["year"] = pd.to_datetime(work.trade_date).dt.year
    work["expected_direction"] = work.factor_id.map(EXPECTED_DIRECTIONS)
    work["directed_value"] = work.value * work.expected_direction
    return (
        work.groupby(["factor_id", "metric", "year"], as_index=False)
        .agg(value=("directed_value", "mean"), dates=("directed_value", "count"))
        .sort_values(["factor_id", "metric", "year"])
    )


def run_study(config: StudyConfig) -> dict[str, object]:
    d6 = json.loads(config.d6_manifest.read_text(encoding="utf-8"))
    if d6.get("status") != "complete" or not d6.get("audit", {}).get("passed"):
        raise ValueError("D6 manifest must be complete and audited")
    moneyflow = _moneyflow_signature(config.database)
    if moneyflow["rows"] == 0:
        raise ValueError("raw_moneyflow is empty")
    signature_payload = {
        "version": STUDY_VERSION,
        "d6": d6["signature"],
        "moneyflow": moneyflow,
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
            panel = build_moneyflow_year_panel(
                config.database, d6_cache / f"panel-{year}.parquet", year
            )
            daily, coverage = year_factor_metrics(
                panel, factors=MONEYFLOW_FACTORS
            )
            coverage["year"] = year
            panel_rows[str(year)] = int(len(panel))
            _atomic_parquet(daily, daily_path)
            _atomic_parquet(coverage, coverage_path)
            print(
                json.dumps(
                    {
                        "stage": "year",
                        "year": year,
                        "panel_rows": len(panel),
                        "daily_rows": len(daily),
                    },
                    ensure_ascii=False,
                ),
                flush=True,
            )
        if "year" not in coverage:
            coverage["year"] = year
        daily_parts.append(daily)
        coverage_parts.append(coverage)
    daily = pd.concat(daily_parts, ignore_index=True)
    coverage = pd.concat(coverage_parts, ignore_index=True)
    repository = QuantRepository(config.database, read_only=True)
    try:
        calendar = pd.DatetimeIndex(
            repository.load_trade_dates(
                pd.Timestamp("2016-01-01").date(),
                pd.Timestamp("2026-08-27").date(),
            )
        )
    finally:
        repository.close()
    cards, bootstrap = build_candidate_cards(
        daily,
        coverage,
        calendar=calendar,
        factors=MONEYFLOW_FACTORS,
        samples=config.bootstrap_samples,
        seed=config.seed,
    )
    cards = enforce_preregistered_directions(cards)
    yearly = _yearly_summary(daily)
    cards.to_csv(config.output / "candidate_cards.csv", index=False)
    daily.to_csv(config.output / "daily.csv", index=False)
    coverage.to_csv(config.output / "coverage.csv", index=False)
    bootstrap.to_csv(config.output / "bootstrap.csv", index=False)
    yearly.to_csv(config.output / "yearly.csv", index=False)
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
        raise AssertionError("D9 output audit failed")
    manifest.update(
        {
            "status": "complete",
            "audit": audit,
            "confirmed_factors": confirmed,
            "next_stage": (
                "d9b_signal_transfer" if confirmed else "point_in_time_fundamentals"
            ),
        }
    )
    manifest_path.write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(
        json.dumps(
            {"stage": "complete", "confirmed": confirmed}, ensure_ascii=False
        ),
        flush=True,
    )
    return {
        "cards": cards,
        "daily": daily,
        "coverage": coverage,
        "bootstrap": bootstrap,
        "yearly": yearly,
        "audit": audit,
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
    run_study(
        StudyConfig(
            database=values.db,
            d6_manifest=values.d6_manifest,
            output=values.output,
            cache_dir=values.cache_dir,
            bootstrap_samples=values.bootstrap_samples,
            seed=values.seed,
        )
    )


if __name__ == "__main__":
    main()
