"""D11B transfer of the confirmed book-yield factor to legacy signals."""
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


SIGNAL_IDS = ("double5", "b1_v2", "brick_strong")
CANDIDATE_IDS = tuple(f"{signal}__book_yield" for signal in SIGNAL_IDS)
STUDY_VERSION = "book-yield-transfer.d11b.v1"


@dataclass(frozen=True)
class StudyConfig:
    database: Path
    d7_manifest: Path
    d6_manifest: Path
    d11_manifest: Path
    output: Path
    bootstrap_samples: int = 1000
    seed: int = 7


def build_book_yield_events(
    database: str | Path,
    d6_cache: str | Path,
    events: pd.DataFrame,
) -> pd.DataFrame:
    """Score signal events by the full same-day historical-industry universe."""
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
                """
                WITH valid AS (
                    SELECT
                        p.ts_code,
                        CAST(p.trade_date AS DATE) AS trade_date,
                        p.industry,
                        p.strict_excess,
                        1.0 / v.pb AS book_yield,
                        percent_rank() OVER (
                            PARTITION BY CAST(p.trade_date AS DATE), p.industry
                            ORDER BY 1.0 / v.pb
                        ) AS factor_score
                    FROM read_parquet(?) p
                    JOIN raw_daily_valuation v
                      ON p.ts_code = v.ts_code
                     AND CAST(p.trade_date AS DATE) = v.trade_date
                    WHERE v.pb > 0
                )
                SELECT e.*, s.strict_excess, s.book_yield, s.factor_score
                FROM _events e
                LEFT JOIN valid s
                  ON e.ts_code = s.ts_code
                 AND CAST(e.signal_date AS DATE) = s.trade_date
                ORDER BY e.signal_id, e.ts_code, e.signal_date
                """,
                [str(panel_path)],
            ).df()
            connection.unregister("_events")
            parts.append(scored)
    finally:
        connection.close()
    result = pd.concat(parts, ignore_index=True) if parts else work.copy()
    result["signal_date"] = pd.to_datetime(result.signal_date)
    result["factor_id"] = "book_yield"
    result["candidate_id"] = result.signal_id.astype(str) + "__book_yield"
    result["factor_hit"] = pd.to_numeric(
        result.get("factor_score"), errors="coerce"
    ).ge(0.80).fillna(False)
    keys = ["candidate_id", "ts_code", "signal_date"]
    if result[keys].duplicated().any():
        raise ValueError("book-yield transfer events are not unique")
    return result


def _file_hash(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def run_study(config: StudyConfig) -> dict[str, object]:
    d7 = json.loads(config.d7_manifest.read_text(encoding="utf-8"))
    d6 = json.loads(config.d6_manifest.read_text(encoding="utf-8"))
    d11 = json.loads(config.d11_manifest.read_text(encoding="utf-8"))
    for name, manifest in (("D7", d7), ("D6", d6), ("D11", d11)):
        if manifest.get("status") != "complete" or not manifest.get("audit", {}).get("passed"):
            raise ValueError(f"{name} manifest must be complete and audited")
    if "book_yield" not in d11.get("confirmed_factors", []):
        raise ValueError("D11 must confirm book_yield before transfer")
    cache = Path(d7["cache"])
    event_path = cache / "selected-events.parquet"
    events = pd.read_parquet(event_path)
    events = events.loc[events.period.ne("purged")].copy()
    expanded = build_book_yield_events(config.database, Path(d6["cache"]), events)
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
    cards, daily, yearly = analyze_transfer_matrix(
        expanded,
        calendar=calendar,
        candidate_ids=CANDIDATE_IDS,
        samples=config.bootstrap_samples,
        seed=config.seed,
    )
    config.output.mkdir(parents=True, exist_ok=True)
    stored_columns = [
        "candidate_id", "signal_id", "factor_id", "ts_code", "signal_date",
        "entry_date", "exit_date", "status", "slot_return", "strict_excess",
        "book_yield", "factor_score", "factor_hit", "period",
    ]
    stored = expanded.reindex(columns=[c for c in stored_columns if c in expanded])
    stored.to_parquet(config.output / "events.parquet", index=False, compression="zstd")
    cards.to_csv(config.output / "candidate_cards.csv", index=False)
    daily.to_csv(config.output / "daily.csv", index=False)
    yearly.to_csv(config.output / "yearly.csv", index=False)
    audit = audit_transfer_outputs(cards, stored, candidate_ids=CANDIDATE_IDS)
    (config.output / "audit.json").write_text(
        json.dumps(audit, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    if not audit["passed"]:
        raise AssertionError("D11B output audit failed")
    signature_inputs = {
        "d7": d7["signature"],
        "d6": d6["signature"],
        "d11": d11["signature"],
        "code": _file_hash(Path(__file__)),
        "threshold": 0.80,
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
            "signals": list(SIGNAL_IDS),
            "factor": "book_yield",
            "threshold": "same-day historical-industry percentile >= 0.80",
            "threshold_search": False,
        },
        "audit": audit,
        "selected_candidates": audit["selected_candidates"],
        "evidence_status": "retrospective walk-forward; historical periods have been examined",
    }
    (config.output / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(json.dumps({"stage": "complete", "selected": audit["selected_candidates"]}, ensure_ascii=False), flush=True)
    return {"cards": cards, "daily": daily, "yearly": yearly, "audit": audit}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", required=True, type=Path)
    parser.add_argument("--d7-manifest", required=True, type=Path)
    parser.add_argument("--d6-manifest", required=True, type=Path)
    parser.add_argument("--d11-manifest", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--bootstrap-samples", type=int, default=1000)
    parser.add_argument("--seed", type=int, default=7)
    values = parser.parse_args()
    run_study(StudyConfig(database=values.db, d7_manifest=values.d7_manifest, d6_manifest=values.d6_manifest, d11_manifest=values.d11_manifest, output=values.output, bootstrap_samples=values.bootstrap_samples, seed=values.seed))


if __name__ == "__main__":
    main()
