"""D13B transfer of positive-cash low-PB value to legacy entry signals."""
from __future__ import annotations

import argparse
from dataclasses import asdict, dataclass
import hashlib
import json
from pathlib import Path

import duckdb
import pandas as pd

from core.quant.data.repository import QuantRepository
from core.quant.research.factor_transfer_matrix import (
    analyze_transfer_matrix,
    audit_transfer_outputs,
)
from core.quant.research.financial_point_in_time import FINANCIAL_SNAPSHOT_SQL


SIGNAL_IDS = ("double5", "b1_v2", "brick_strong")
FACTOR_ID = "book_positive_cash"
CANDIDATE_IDS = tuple(f"{signal}__{FACTOR_ID}" for signal in SIGNAL_IDS)
MAX_FINANCIAL_AGE_DAYS = 550
STUDY_VERSION = "cash-value-transfer.d13b.v1"


@dataclass(frozen=True)
class StudyConfig:
    database: Path
    d7_manifest: Path
    d6_manifest: Path
    d13_manifest: Path
    output: Path
    bootstrap_samples: int = 1000
    seed: int = 7


def build_cash_value_events(
    database: str | Path,
    d6_cache: str | Path,
    events: pd.DataFrame,
) -> pd.DataFrame:
    """Rank eligible positive-cash low-PB stocks on the full industry universe."""
    required = {"signal_id", "ts_code", "signal_date", "slot_return", "period"}
    missing = required.difference(events.columns)
    if missing:
        raise ValueError(f"missing transfer event columns: {sorted(missing)}")
    work = events.copy()
    work["signal_date"] = pd.to_datetime(work.signal_date)
    unknown = set(work.signal_id.dropna().unique()).difference(SIGNAL_IDS)
    if unknown:
        raise ValueError(f"unknown transfer signals: {sorted(unknown)}")
    parts: list[pd.DataFrame] = []
    connection = duckdb.connect(str(database), read_only=True)
    try:
        for year, year_events in work.groupby(work.signal_date.dt.year):
            panel_path = Path(d6_cache) / f"panel-{int(year)}.parquet"
            if not panel_path.exists():
                raise FileNotFoundError(panel_path)
            connection.register("_events", year_events)
            scored = connection.execute(
                f"""
                WITH point_in_time AS (
                    SELECT
                        p.ts_code,
                        CAST(p.trade_date AS DATE) AS trade_date,
                        p.industry,
                        p.strict_excess,
                        1.0 / v.pb AS factor_value,
                        f.q_ocf_to_sales,
                        date_diff(
                            'day', f.ann_date, CAST(p.trade_date AS DATE)
                        ) AS financial_age_days
                    FROM read_parquet(?) p
                    JOIN raw_daily_valuation v
                      ON p.ts_code = v.ts_code
                     AND CAST(p.trade_date AS DATE) = v.trade_date
                    ASOF LEFT JOIN {FINANCIAL_SNAPSHOT_SQL} f
                      ON p.ts_code = f.ts_code
                     AND CAST(p.trade_date AS DATE) > f.ann_date
                    WHERE v.pb > 0
                ),
                eligible AS (
                    SELECT *, percent_rank() OVER (
                        PARTITION BY trade_date, industry
                        ORDER BY factor_value
                    ) AS factor_score
                    FROM point_in_time
                    WHERE q_ocf_to_sales > 0
                      AND financial_age_days <= ?
                )
                SELECT e.*, s.strict_excess, s.factor_value,
                       s.q_ocf_to_sales, s.financial_age_days, s.factor_score
                FROM _events e
                LEFT JOIN eligible s
                  ON e.ts_code = s.ts_code
                 AND CAST(e.signal_date AS DATE) = s.trade_date
                ORDER BY e.signal_id, e.ts_code, e.signal_date
                """,
                [str(panel_path), MAX_FINANCIAL_AGE_DAYS],
            ).df()
            connection.unregister("_events")
            parts.append(scored)
    finally:
        connection.close()
    result = pd.concat(parts, ignore_index=True) if parts else work.copy()
    result["signal_date"] = pd.to_datetime(result.signal_date)
    result["factor_id"] = FACTOR_ID
    result["candidate_id"] = result.signal_id.astype(str) + "__" + FACTOR_ID
    result["factor_hit"] = pd.to_numeric(
        result.get("factor_score"), errors="coerce"
    ).ge(0.80).fillna(False)
    keys = ["candidate_id", "ts_code", "signal_date"]
    if result[keys].duplicated().any():
        raise ValueError("cash-value transfer events are not unique")
    return result


def _file_hash(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def run_study(config: StudyConfig) -> dict[str, object]:
    d7 = json.loads(config.d7_manifest.read_text(encoding="utf-8"))
    d6 = json.loads(config.d6_manifest.read_text(encoding="utf-8"))
    d13 = json.loads(config.d13_manifest.read_text(encoding="utf-8"))
    for name, manifest in (("D7", d7), ("D6", d6), ("D13", d13)):
        if manifest.get("status") != "complete" or not manifest.get("audit", {}).get("passed"):
            raise ValueError(f"{name} manifest must be complete and audited")
    if FACTOR_ID not in d13.get("confirmed_factors", []):
        raise ValueError(f"D13 must confirm {FACTOR_ID} before transfer")
    event_path = Path(d7["cache"]) / "selected-events.parquet"
    events = pd.read_parquet(event_path)
    events = events.loc[events.period.ne("purged")].copy()
    expanded = build_cash_value_events(
        config.database, Path(d6["cache"]), events
    )
    repository = QuantRepository(config.database, read_only=True)
    try:
        calendar = pd.DatetimeIndex(repository.load_trade_dates(
            pd.Timestamp("2016-01-01").date(),
            pd.Timestamp("2026-08-27").date(),
        ))
    finally:
        repository.close()
    cards, daily, yearly = analyze_transfer_matrix(
        expanded, calendar=calendar, candidate_ids=CANDIDATE_IDS,
        samples=config.bootstrap_samples, seed=config.seed,
    )
    config.output.mkdir(parents=True, exist_ok=True)
    stored_columns = [
        "candidate_id", "signal_id", "factor_id", "ts_code", "signal_date",
        "entry_date", "exit_date", "status", "slot_return", "strict_excess",
        "factor_value", "q_ocf_to_sales", "financial_age_days",
        "factor_score", "factor_hit", "period",
    ]
    stored = expanded.reindex(columns=[
        column for column in stored_columns if column in expanded
    ])
    stored.to_parquet(
        config.output / "events.parquet", index=False, compression="zstd"
    )
    cards.to_csv(config.output / "candidate_cards.csv", index=False)
    daily.to_csv(config.output / "daily.csv", index=False)
    yearly.to_csv(config.output / "yearly.csv", index=False)
    audit = audit_transfer_outputs(
        cards, stored, candidate_ids=CANDIDATE_IDS
    )
    (config.output / "audit.json").write_text(
        json.dumps(audit, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    if not audit["passed"]:
        raise AssertionError("D13B output audit failed")
    signature_inputs = {
        "d7": d7["signature"], "d6": d6["signature"],
        "d13": d13["signature"], "code": _file_hash(Path(__file__)),
        "threshold": 0.80, "max_financial_age_days": MAX_FINANCIAL_AGE_DAYS,
    }
    manifest = {
        "version": STUDY_VERSION,
        "status": "complete",
        "signature": hashlib.sha256(
            json.dumps(signature_inputs, sort_keys=True).encode()
        ).hexdigest(),
        "config": {
            key: str(value) if isinstance(value, Path) else value
            for key, value in asdict(config).items()
        },
        "inputs": signature_inputs,
        "hypothesis_family": {
            "signals": list(SIGNAL_IDS), "factor": FACTOR_ID,
            "threshold": "positive cash and same-day industry percentile >= 0.80",
            "threshold_search": False,
        },
        "audit": audit,
        "selected_candidates": audit["selected_candidates"],
        "evidence_status": (
            "retrospective walk-forward; historical periods have been examined"
        ),
    }
    (config.output / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(json.dumps({
        "stage": "complete", "selected": audit["selected_candidates"],
    }, ensure_ascii=False), flush=True)
    return {"cards": cards, "daily": daily, "yearly": yearly, "audit": audit}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", required=True, type=Path)
    parser.add_argument("--d7-manifest", required=True, type=Path)
    parser.add_argument("--d6-manifest", required=True, type=Path)
    parser.add_argument("--d13-manifest", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--bootstrap-samples", type=int, default=1000)
    parser.add_argument("--seed", type=int, default=7)
    values = parser.parse_args()
    run_study(StudyConfig(
        database=values.db, d7_manifest=values.d7_manifest,
        d6_manifest=values.d6_manifest, d13_manifest=values.d13_manifest,
        output=values.output, bootstrap_samples=values.bootstrap_samples,
        seed=values.seed,
    ))


if __name__ == "__main__":
    main()
