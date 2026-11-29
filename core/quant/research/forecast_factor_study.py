"""D12B point-in-time earnings-forecast catalyst factor census."""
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
    "forecast_midpoint": 1,
    "forecast_lower_bound": 1,
    "forecast_revision": 1,
    "forecast_positive_type": 1,
}
FORECAST_FACTORS = (
    CensusFactor("forecast_midpoint", "forecast_midpoint", "forecast", minimum_coverage=0.40),
    CensusFactor("forecast_lower_bound", "forecast_lower_bound", "forecast", minimum_coverage=0.40),
    CensusFactor("forecast_revision", "forecast_revision", "forecast", minimum_coverage=0.10),
    CensusFactor("forecast_positive_type", "forecast_positive_type", "forecast", minimum_coverage=0.40),
)
POSITIVE_TYPES = frozenset({"预增", "扭亏", "续盈", "略增"})
NEGATIVE_TYPES = frozenset({"预减", "首亏", "续亏", "略减"})
STUDY_VERSION = "forecast-factor-census.d12b.v1"


@dataclass(frozen=True)
class StudyConfig:
    database: Path
    d6_manifest: Path
    output: Path
    cache_dir: Path
    bootstrap_samples: int = 1000
    seed: int = 7


def _prepare_forecasts(raw: pd.DataFrame) -> pd.DataFrame:
    frame = raw.copy()
    frame["ann_date"] = pd.to_datetime(frame.ann_date)
    frame["end_date"] = pd.to_datetime(frame.end_date)
    low = pd.to_numeric(frame.p_change_min, errors="coerce")
    high = pd.to_numeric(frame.p_change_max, errors="coerce")
    frame["forecast_midpoint"] = pd.concat([low, high], axis=1).mean(axis=1, skipna=True)
    frame["forecast_lower_bound"] = low
    frame = frame.sort_values(["ts_code", "end_date", "ann_date"], kind="mergesort")
    frame["forecast_revision"] = frame.groupby(
        ["ts_code", "end_date"], sort=False
    ).forecast_midpoint.diff()
    types = frame.forecast_type.astype(str)
    frame["forecast_positive_type"] = np.select(
        [types.isin(POSITIVE_TYPES), types.isin(NEGATIVE_TYPES)],
        [1.0, 0.0],
        default=np.nan,
    )
    return frame


def build_forecast_year_panel(
    database: str | Path, d6_panel_path: str | Path, year: int
) -> pd.DataFrame:
    labels = pd.read_parquet(
        d6_panel_path,
        columns=["ts_code", "trade_date", "industry", "slot_return", "market_excess", "industry_excess", "strict_excess"],
    )
    labels["trade_date"] = pd.to_datetime(labels.trade_date)
    calendar = np.array(sorted(labels.trade_date.unique()), dtype="datetime64[ns]")
    connection = duckdb.connect(str(database), read_only=True)
    try:
        raw = connection.execute(
            "SELECT * FROM raw_forecast WHERE ann_date <= ? ORDER BY ts_code, end_date, ann_date",
            [pd.Timestamp(year=year, month=12, day=31).date()],
        ).df()
    finally:
        connection.close()
    if raw.empty:
        return labels.iloc[0:0].assign(
            forecast_midpoint=np.nan,
            forecast_lower_bound=np.nan,
            forecast_revision=np.nan,
            forecast_positive_type=np.nan,
        )
    forecasts = _prepare_forecasts(raw)
    announcement = forecasts.ann_date.to_numpy(dtype="datetime64[ns]")
    positions = np.searchsorted(calendar, announcement, side="right")
    valid = positions < len(calendar)
    forecasts = forecasts.loc[valid].copy()
    forecasts["trade_date"] = pd.to_datetime(calendar[positions[valid]])
    forecasts = forecasts.loc[forecasts.trade_date.dt.year.eq(year)]
    forecasts = (
        forecasts.sort_values(
            ["ts_code", "trade_date", "end_date", "ann_date"],
            ascending=[True, True, False, False],
            kind="mergesort",
        )
        .drop_duplicates(["ts_code", "trade_date"], keep="first")
    )
    factor_columns = list(EXPECTED_DIRECTIONS)
    return (
        labels.merge(
            forecasts[["ts_code", "trade_date", "ann_date", "end_date", "forecast_type", *factor_columns]],
            on=["ts_code", "trade_date"],
            how="inner",
            validate="one_to_one",
        )
        .sort_values(["trade_date", "ts_code"], kind="mergesort")
        .reset_index(drop=True)
    )


def enforce_preregistered_directions(cards: pd.DataFrame) -> pd.DataFrame:
    required = {"factor_id", "direction", "all_discovery_gates", "all_confirmation_gates", "classification"}
    missing = required.difference(cards.columns)
    if missing:
        raise ValueError(f"missing forecast card columns: {sorted(missing)}")
    result = cards.copy()
    expected = result.factor_id.map(EXPECTED_DIRECTIONS)
    if expected.isna().any():
        raise ValueError("unknown forecast factor")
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


def _yearly_summary(daily: pd.DataFrame) -> pd.DataFrame:
    work = daily.loc[daily.metric.isin(["main_spread", "strict_spread"])].copy()
    work["year"] = pd.to_datetime(work.trade_date).dt.year
    return work.groupby(["factor_id", "metric", "year"], as_index=False).agg(value=("value", "mean"), dates=("value", "count"))


def run_study(config: StudyConfig) -> dict[str, object]:
    d6 = json.loads(config.d6_manifest.read_text(encoding="utf-8"))
    if d6.get("status") != "complete" or not d6.get("audit", {}).get("passed"):
        raise ValueError("D6 manifest must be complete and audited")
    connection = duckdb.connect(str(config.database), read_only=True)
    try:
        signature_row = connection.execute(
            "SELECT COUNT(*), MIN(ann_date), MAX(ann_date), COUNT(DISTINCT ts_code) FROM raw_forecast"
        ).fetchone()
    finally:
        connection.close()
    if not signature_row[0]:
        raise ValueError("raw_forecast is empty")
    inputs = {
        "version": STUDY_VERSION,
        "d6": d6["signature"],
        "forecast": {"rows": int(signature_row[0]), "min": str(signature_row[1]), "max": str(signature_row[2]), "codes": int(signature_row[3])},
        "code": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
    }
    signature = hashlib.sha256(json.dumps(inputs, sort_keys=True).encode()).hexdigest()
    cache = config.cache_dir / signature[:20]
    cache.mkdir(parents=True, exist_ok=True)
    config.output.mkdir(parents=True, exist_ok=True)
    manifest_path = config.output / "manifest.json"
    manifest: dict[str, object] = {
        "version": STUDY_VERSION, "status": "running", "signature": signature,
        "config": {key: str(value) if isinstance(value, Path) else value for key, value in asdict(config).items()},
        "inputs": inputs, "cache": str(cache.resolve()),
        "factors": list(EXPECTED_DIRECTIONS), "expected_directions": EXPECTED_DIRECTIONS,
        "availability_rule": "first trade_date strictly after ann_date",
        "evidence_status": "retrospective walk-forward; historical periods have been examined",
    }
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    d6_cache = Path(d6["cache"])
    daily_parts: list[pd.DataFrame] = []
    coverage_parts: list[pd.DataFrame] = []
    panel_rows: dict[str, int] = {}
    for year in range(2016, 2027):
        panel = build_forecast_year_panel(config.database, d6_cache / f"panel-{year}.parquet", year)
        daily, coverage = year_factor_metrics(panel, factors=FORECAST_FACTORS)
        coverage["year"] = year
        panel_rows[str(year)] = int(len(panel))
        _atomic_parquet(daily, cache / f"daily-{year}.parquet")
        _atomic_parquet(coverage, cache / f"coverage-{year}.parquet")
        daily_parts.append(daily)
        coverage_parts.append(coverage)
        print(json.dumps({"stage": "year", "year": year, "event_rows": len(panel), "daily_rows": len(daily)}, ensure_ascii=False), flush=True)
    daily = pd.concat(daily_parts, ignore_index=True)
    coverage = pd.concat(coverage_parts, ignore_index=True)
    repository = QuantRepository(config.database, read_only=True)
    try:
        calendar = pd.DatetimeIndex(repository.load_trade_dates(pd.Timestamp("2016-01-01").date(), pd.Timestamp("2026-08-27").date()))
    finally:
        repository.close()
    cards, bootstrap = build_candidate_cards(daily, coverage, calendar=calendar, factors=FORECAST_FACTORS, samples=config.bootstrap_samples, seed=config.seed)
    cards = enforce_preregistered_directions(cards)
    yearly = _yearly_summary(daily)
    for name, frame in (("candidate_cards", cards), ("daily", daily), ("coverage", coverage), ("bootstrap", bootstrap), ("yearly", yearly)):
        frame.to_csv(config.output / f"{name}.csv", index=False)
    duplicates = int(daily[["factor_id", "trade_date", "metric"]].duplicated().sum())
    confirmed = cards.loc[cards.classification.eq("confirmed"), "factor_id"].tolist()
    audit = {"passed": bool(len(cards) == 4 and duplicates == 0 and all(v > 0 for v in panel_rows.values())), "factor_count": len(cards), "event_rows": panel_rows, "duplicate_daily_metrics": duplicates, "confirmed_factors": confirmed}
    (config.output / "audit.json").write_text(json.dumps(audit, ensure_ascii=False, indent=2), encoding="utf-8")
    if not audit["passed"]:
        raise AssertionError("D12B output audit failed")
    manifest.update({"status": "complete", "audit": audit, "confirmed_factors": confirmed, "next_stage": "forecast_signal_transfer" if confirmed else "new_information_family"})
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
