"""Verify an input bundle and save a separate audit/snapshot, never overwrite it."""
from __future__ import annotations

import argparse
from datetime import date
import json
from pathlib import Path
import shutil

import duckdb
import pyarrow.parquet as pq

from core.quant.contracts import STANDARD_BAR_COLUMNS
from core.quant.data.repository import QuantRepository
from core.quant.factors.zg_brick import BRICK_V1
from core.strategy_two.inputs import ROOT, _write_json, audit_source, sha256_file

# Reviewed patch: quote-join in the adjustment audit + audit_revision field.
# This is an exact before/after pair, NOT a blanket waiver for inputs.py.
AUDIT_ONLY_CORRECTION = (
    "4a29db465ff4967390dadc1354330085786ce9d2438c23eb225445aa7a13f301",
    "e5ae3ac0a6e72fae09f9737d36d0f9f380409faaa53689c18379eb611873e15d",
)


def verify_bundle(database: Path, bundle: Path, output: Path) -> dict:
    database, bundle, output = (Path(p).resolve() for p in (database, bundle, output))
    if output.exists():
        raise FileExistsError(output)
    manifest_path = bundle / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    if manifest["status"] != "complete":
        raise ValueError("input bundle is not complete")
    if sha256_file(database) != manifest["source_sha256"]:
        raise ValueError("source hash mismatch")
    wal = Path(str(database) + ".wal")
    if wal.exists() and wal.stat().st_size:
        raise ValueError("source has an active WAL")
    expected = set(STANDARD_BAR_COLUMNS) | {c.name for c in BRICK_V1.output_columns} | {
        "observed_history", "trend20", "vol20", "liquidity20", "research_eligible",
        "entry_naked", "entry_basic", "entry_strong",
    }
    rows, parts = 0, []
    for entry in manifest["parts"]:
        target = (bundle / entry["path"]).resolve()
        if not target.is_relative_to(bundle / "features"):
            raise ValueError("part path outside feature root")
        if sha256_file(target) != entry["sha256"]:
            raise ValueError("part hash mismatch: " + entry["path"])
        metadata = pq.read_metadata(target)
        if set(metadata.schema.names) != expected or metadata.num_rows != entry["rows"]:
            raise ValueError("unexpected schema or row count: " + entry["path"])
        rows += metadata.num_rows
        parts.append(str(target))
    if not parts or rows != manifest["features"]["rows"]:
        raise ValueError("bundle row total mismatch")
    non_feature_drift = []
    for relative, digest in manifest["code_hashes"].items():
        current = sha256_file(ROOT / relative)
        if current != digest:
            if relative == "core/strategy_two/inputs.py" and (digest, current) == AUDIT_ONLY_CORRECTION:
                non_feature_drift.append(relative)
            else:
                raise ValueError("feature dependency changed: " + relative)
    connection = duckdb.connect()
    try:
        result = connection.execute("""SELECT year(trade_date) AS year,count(*) AS row_count,
            sum(CAST(research_eligible AS BIGINT)) AS eligible,
            sum(CAST(entry_naked AS BIGINT)) AS naked,sum(CAST(entry_basic AS BIGINT)) AS basic,
            sum(CAST(entry_strong AS BIGINT)) AS strong FROM read_parquet(?) GROUP BY 1 ORDER BY 1""", [parts])
        columns = [item[0] for item in result.description]
        yearly = [dict(zip(columns, row)) for row in result.fetchall()]
        result = connection.execute("""SELECT
            count(*) FILTER(WHERE entry_basic AND strength=0) AS basic_zero_strength,
            count(*) FILTER(WHERE entry_basic AND strength>0 AND strength<=0.67) AS basic_weak,
            count(*) FILTER(WHERE entry_strong) AS strong,
            count(*) FILTER(WHERE research_eligible AND observed_history<114) AS insufficient_history
            FROM read_parquet(?)""", [parts])
        profile = dict(zip([item[0] for item in result.description], result.fetchone()))
    finally:
        connection.close()
    repo = QuantRepository(database, read_only=True)
    try:
        audit = audit_source(repo, date.fromisoformat(manifest["start"]), date.fromisoformat(manifest["end"]))
    finally:
        repo.close()
    if sha256_file(database) != manifest["source_sha256"] or (wal.exists() and wal.stat().st_size):
        raise ValueError("source changed during verification")
    output.mkdir(parents=True, exist_ok=False)
    _write_json(output / "source_audit_revision2.json", audit)
    _write_json(output / "feature_profile.json", {"by_year": yearly, "strength": profile})
    sources = sorted(set((ROOT / "core/quant").rglob("*.py")) | set((ROOT / "core/strategy_two").glob("*.py")))
    snapshots = {}
    for source in sources:
        relative = source.relative_to(ROOT)
        destination = output / "implementation" / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, destination)
        snapshots[relative.as_posix()] = sha256_file(destination)
    verification = dict(
        status="pass", certification="Artifact/source integrity and input schema, not complete ST/CA economic certification",
        bundle=str(bundle), manifest_sha256=sha256_file(manifest_path), source_sha256=manifest["source_sha256"],
        rows=rows, parts_checked=len(parts), insufficient_history=profile["insufficient_history"],
        implementation_snapshot_files=len(snapshots), implementation_hashes=snapshots,
        source_audit_sha256=sha256_file(output / "source_audit_revision2.json"),
        profile_sha256=sha256_file(output / "feature_profile.json"),
        non_feature_orchestrator_drift=non_feature_drift,
        correction="Original audit retained; revision 2 compares factors only on quoted dates. No feature-generation dependency drift allowed.",
    )
    _write_json(output / "verification.json", verification)
    return verification


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", type=Path, default=ROOT / "data/quant/quant.duckdb")
    parser.add_argument("--bundle", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    result = verify_bundle(args.database, args.bundle, args.output)
    print(json.dumps({key: result[key] for key in ("status", "certification", "rows", "parts_checked", "implementation_snapshot_files", "non_feature_orchestrator_drift")}), flush=True)


if __name__ == "__main__":
    main()
