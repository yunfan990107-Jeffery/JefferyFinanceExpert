"""Frozen same-date, label-blind matches; no forward prices are read."""
from __future__ import annotations

import argparse
from datetime import date
import json
from pathlib import Path

import duckdb
import numpy as np
import pandas as pd
from scipy.spatial import cKDTree

from core.strategy_two.inputs import ROOT, _write_json, sha256_file
from core.strategy_two.verify import verify_bundle

FIELDS = ["trend20", "vol20", "liquidity20"]
VARIANTS = ["entry_naked", "entry_basic", "entry_strong"]
COLUMNS = ["ts_code", "trade_date", "variant", "matched", "control_0", "control_1", "control_2", "distance", "max_rank_gap"]


def match_day(frame: pd.DataFrame, entry_field: str, *, caliper=0.20) -> pd.DataFrame:
    if frame.trade_date.nunique() != 1:
        raise ValueError("matching requires one date")
    if frame.ts_code.duplicated().any():
        raise ValueError("duplicate stock/date input")
    if not 0 <= caliper <= 1:
        raise ValueError("caliper out of range")
    pool = frame.loc[frame.research_eligible.fillna(False)].sort_values("ts_code").reset_index(drop=True)
    if not np.isfinite(pool[FIELDS].to_numpy(dtype=float)).all():
        raise ValueError("missing matching features")
    ranks = pool[FIELDS].rank(method="average", pct=True).to_numpy(dtype=float)
    case_mask = pool[entry_field].fillna(False).to_numpy(dtype=bool)
    case_indices, peer_indices = np.flatnonzero(case_mask), np.flatnonzero(~case_mask)
    result = pool.loc[case_mask, ["ts_code", "trade_date"]].reset_index(drop=True).copy()
    result["variant"], result["matched"] = entry_field, False
    for i in range(3):
        result[f"control_{i}"] = pd.Series([None] * len(result), dtype=object)
    result["distance"], result["max_rank_gap"] = np.nan, np.nan
    if len(case_indices) and len(peer_indices) >= 3:
        distances, nearest = cKDTree(ranks[peer_indices]).query(ranks[case_indices], k=3, workers=1)
        distances = np.asarray(distances).reshape(len(case_indices), 3)
        nearest = np.asarray(nearest).reshape(len(case_indices), 3)
        codes = pool.ts_code.to_numpy()
        for row, (case, found, dist) in enumerate(zip(case_indices, nearest, distances)):
            ordered = sorted(zip(dist, peer_indices[found]), key=lambda x: (float(x[0]), codes[x[1]]))
            indices = np.array([x[1] for x in ordered])
            max_gap = float(np.max(np.abs(ranks[indices] - ranks[case])))
            result.loc[row, "distance"] = float(max(x[0] for x in ordered))
            result.loc[row, "max_rank_gap"] = max_gap
            if max_gap <= caliper + 1e-12:
                result.loc[row, "matched"] = True
                for i, index in enumerate(indices):
                    result.loc[row, f"control_{i}"] = codes[index]
    return result.loc[:, COLUMNS]


def build_matches(database: Path, bundle: Path, output: Path) -> dict:
    output, bundle = Path(output).resolve(), Path(bundle).resolve()
    if output.exists():
        raise FileExistsError(output)
    # Fresh verification lives beside the matches; source bundle is untouched.
    verify_bundle(database, bundle, output / "input-validation")
    source = json.loads((bundle / "manifest.json").read_text(encoding="utf-8"))
    paths = [str(bundle / part["path"]) for part in source["parts"]]
    start, end = date.fromisoformat(source["start"]), date.fromisoformat(source["end"])
    manifest = dict(status="running", input_manifest_sha256=sha256_file(bundle / "manifest.json"),
                    protocol_sha256=sha256_file(ROOT / "research/backtests/2026-10-22-strategy-two-brick/EVENT_PROTOCOL.md"),
                    caliper=0.20, controls=3, rank_fields=FIELDS, parts=[], counts={})
    connection = duckdb.connect()
    try:
        for year in range(start.year, end.year + 1):
            daily = connection.execute("""SELECT ts_code,trade_date,research_eligible,
                entry_naked,entry_basic,entry_strong,trend20,vol20,liquidity20
                FROM read_parquet(?) WHERE year(trade_date)=? AND research_eligible
                ORDER BY trade_date,ts_code""", [paths, year]).df()
            if daily.empty:
                continue
            daily["trade_date"] = pd.to_datetime(daily.trade_date).dt.date
            pieces = []
            for _, group in daily.groupby("trade_date", sort=True):
                pieces.extend(match_day(group, variant) for variant in VARIANTS)
            result = pd.concat(pieces, ignore_index=True)
            path = output / f"matches-{year}.parquet"
            result.to_parquet(path, index=False)
            manifest["parts"].append(dict(path=path.name, rows=len(result), sha256=sha256_file(path)))
            for variant, group in result.groupby("variant"):
                totals = manifest["counts"].setdefault(variant, dict(cases=0, matched=0))
                totals["cases"] += len(group)
                totals["matched"] += int(group.matched.sum())
            _write_json(output / "manifest.json", manifest)
            print(json.dumps({"year": year, "cases": len(result), "matched": int(result.matched.sum())}), flush=True)
        manifest["status"] = "complete"
        _write_json(output / "manifest.json", manifest)
        return manifest
    except Exception as error:
        manifest.update(status="failed", error=f"{type(error).__name__}: {error}")
        _write_json(output / "manifest.json", manifest)
        raise
    finally:
        connection.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", type=Path, default=ROOT / "data/quant/quant.duckdb")
    parser.add_argument("--bundle", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    result = build_matches(args.database, args.bundle, args.output)
    print(json.dumps({"status": result["status"], "counts": result["counts"]}), flush=True)


if __name__ == "__main__":
    main()
