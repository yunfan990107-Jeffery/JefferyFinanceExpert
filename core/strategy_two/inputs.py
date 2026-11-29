"""Read-only source audit and immutable label-free feature bundle CLI."""
from __future__ import annotations

import argparse
from datetime import date
import hashlib
import json
from pathlib import Path
import time

import pandas as pd

from core.quant.data.repository import QuantRepository
from core.strategy_two.data import build_features, historical_codes

ROOT = Path(__file__).resolve().parents[2]
POOL = """SELECT * FROM security_master WHERE market='主板' AND (
    (exchange='SSE' AND substr(ts_code,1,3) IN ('600','601','603','605')) OR
    (exchange='SZSE' AND substr(ts_code,1,3) IN ('000','001','002','003')))"""


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for block in iter(lambda: handle.read(8 * 1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def audit_source(repo: QuantRepository, start: date, end: date) -> dict:
    """Count defects without using future labels to select source rows."""
    connection = repo.connection

    def one(query, parameters=()):
        cursor = connection.execute(query, parameters)
        return dict(zip([item[0] for item in cursor.description], cursor.fetchone()))

    master = one(f"""WITH m AS ({POOL}) SELECT count(*) codes,
        count(*) FILTER(WHERE list_status='D') delisted_codes,
        count(*) FILTER(WHERE is_current_st) current_st_codes,
        count(*) FILTER(WHERE list_date IS NULL) missing_list_date,
        count(*) FILTER(WHERE list_status='D' AND delist_date IS NULL) missing_delist_date FROM m""")
    daily = one(f"""WITH m AS ({POOL}) SELECT count(*) AS "rows",
        count(DISTINCT d.ts_code) codes,min(d.trade_date) first_date,max(d.trade_date) last_date,
        count(*) FILTER(WHERE a.adj_factor IS NULL OR NOT isfinite(a.adj_factor) OR a.adj_factor<=0) missing_adjustment,
        count(*) FILTER(WHERE l.up_limit IS NULL OR l.down_limit IS NULL
            OR NOT isfinite(l.up_limit) OR NOT isfinite(l.down_limit)) missing_limits,
        count(*) FILTER(WHERE d.open IS NULL OR d.close IS NULL OR NOT isfinite(d.open)
            OR NOT isfinite(d.close) OR d.open<=0 OR d.close<=0 OR d.high<d.low
            OR d.high<greatest(d.open,d.close) OR d.low>least(d.open,d.close)) invalid_prices,
        count(*) FILTER(WHERE d.vol IS NULL OR d.vol<=0 OR NOT isfinite(d.vol)) invalid_volume,
        count(*) FILTER(WHERE m.list_date IS NULL OR d.trade_date<m.list_date
            OR (m.delist_date IS NOT NULL AND d.trade_date>=m.delist_date)) outside_membership,
        count(*) FILTER(WHERE EXISTS(SELECT 1 FROM raw_suspend s
            WHERE s.ts_code=d.ts_code AND s.trade_date=d.trade_date)) suspended_rows
        FROM raw_daily d JOIN m USING(ts_code)
        LEFT JOIN raw_adj_factor a USING(ts_code,trade_date)
        LEFT JOIN raw_stk_limit l USING(ts_code,trade_date)
        WHERE d.trade_date BETWEEN ? AND ?""", [start, end])
    names = one(f"""WITH m AS ({POOL}) SELECT count(*) records,
        count(DISTINCT n.ts_code) codes,
        count(*) FILTER(WHERE contains(upper(n.name),'ST')) st_records,
        count(*) FILTER(WHERE n.ann_date IS NULL) missing_announcement,
        count(*) FILTER(WHERE n.ann_date>n.start_date) announcement_after_effective,
        count(*) FILTER(WHERE n.end_date<n.start_date) inverted_intervals
        FROM raw_namechange n JOIN m USING(ts_code) WHERE n.start_date<=?""", [end])
    fivepct = one(f"""WITH m AS ({POOL}) SELECT count(*) AS "rows",
        count(*) FILTER(WHERE NOT EXISTS(SELECT 1 FROM raw_namechange n
            WHERE n.ts_code=d.ts_code AND contains(upper(n.name),'ST')
            AND n.start_date<=d.trade_date AND (n.end_date IS NULL OR n.end_date>=d.trade_date))) without_st_name
        FROM raw_daily d JOIN m USING(ts_code) JOIN raw_stk_limit l USING(ts_code,trade_date)
        WHERE d.trade_date BETWEEN ? AND ? AND d.pre_close>0
            AND l.up_limit/d.pre_close BETWEEN 1.04 AND 1.06
            AND l.down_limit/d.pre_close BETWEEN 0.94 AND 0.96""", [start, end])
    actions = one(f"""WITH m AS ({POOL}) SELECT count(*) records,
        count(*) FILTER(WHERE v.cash_div IS NULL) cash_tax_approximation,
        count(*) FILTER(WHERE v.pay_date IS NULL) missing_pay_date,
        count(*) FILTER(WHERE coalesce(v.stk_div,0)>0 AND v.div_listdate IS NULL) missing_share_listdate
        FROM raw_dividend v JOIN m USING(ts_code) WHERE v.ex_date BETWEEN ? AND ?""", [start, end])
    jumps = one(f"""WITH m AS ({POOL}), a AS (
        SELECT a.*,lag(adj_factor) OVER(PARTITION BY a.ts_code ORDER BY trade_date) previous
        FROM raw_adj_factor a JOIN m USING(ts_code)
        JOIN raw_daily d USING(ts_code,trade_date) WHERE a.trade_date<=?)
        SELECT count(*) AS "rows",count(*) FILTER(WHERE NOT EXISTS(
            SELECT 1 FROM raw_dividend v WHERE v.ts_code=a.ts_code AND v.ex_date=a.trade_date)) without_dividend_ex_date
        FROM a WHERE trade_date>=? AND abs(adj_factor/previous-1)>1e-6""", [end, start])
    return {
        "audit_revision": 2, "start": start, "end": end, "master": master, "daily": daily,
        "namechange": names, "five_percent_limit_diagnostic": fivepct,
        "corporate_actions": actions, "adjustment_jumps": jumps,
        "limitations": [
            "ST is an approximate effective-name history, not a certified point-in-time daily ST feed.",
            "5% limits are a diagnostic, not definitive evidence of ST or a substitute source.",
            "Adjustment jumps without a dividend row may be rights issues or missing corporate actions.",
            "Missing limit prices block fills; do not drop held positions or invent exit prices.",
            "Daily closing volume is an ex-post capacity proxy, not known opening-auction liquidity.",
        ],
    }


def _write_json(path: Path, payload: dict):
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2, default=str) + "\n", encoding="utf-8")


def build_input_bundle(database: Path, output: Path, *, start: date = date(2016, 1, 4),
                       end: date | None = None, chunk_size: int = 64,
                       limit_codes: int | None = None) -> dict:
    """Fresh output directory only; never overwrite source/previous evidence."""
    database, output = Path(database).resolve(), Path(output).resolve()
    if chunk_size <= 0:
        raise ValueError("chunk_size must be positive")
    if limit_codes is not None and limit_codes <= 0:
        raise ValueError("limit_codes must be positive")
    if output.exists():
        raise FileExistsError(output)
    if not database.is_file():
        raise FileNotFoundError(database)
    wal = Path(str(database) + ".wal")
    if wal.exists() and wal.stat().st_size:
        raise RuntimeError("source has a WAL; use a quiescent checkpointed database")
    source_hash = sha256_file(database)
    repo = QuantRepository(database, read_only=True)
    timer = time.monotonic()
    try:
        available_start, available_end = repo.connection.execute("SELECT min(trade_date),max(trade_date) FROM raw_daily").fetchone()
        end = available_end if end is None else end
        if not available_start or not (available_start <= start <= end <= available_end):
            raise ValueError("requested interval is outside the source")
        audit = audit_source(repo, start, end)
        if audit["daily"]["missing_adjustment"] or audit["daily"]["invalid_prices"]:
            raise ValueError("source has blocking adjustment/price defects")
        master = repo.connection.execute("SELECT * FROM security_master").df()
        codes = historical_codes(master)
        codes = codes if limit_codes is None else codes[:limit_codes]
        sources = sorted(set((ROOT / "core/quant").rglob("*.py")) | set(Path(__file__).parent.glob("*.py")))
        manifest = dict(
            status="running", source=str(database), source_sha256=source_hash,
            start=str(start), end=str(end), history_start=str(available_start),
            history_policy="all available past rows per stock; minimum 114 observations",
            codes=codes, diagnostic_subset=limit_codes is not None, parts=[],
            features={"rows": 0, "eligible_rows": 0, "entry_naked": 0, "entry_basic": 0, "entry_strong": 0},
            code_hashes={str(p.relative_to(ROOT)).replace("\\", "/"): sha256_file(p) for p in sources},
            config={"factor": "zg.brick.v1", "factor_params": "registered defaults, threshold 0.67", "matching_fields": ["trend20", "vol20", "liquidity20"]},
        )
        output.mkdir(parents=True, exist_ok=False)
        (output / "features").mkdir()
        _write_json(output / "source_audit.json", audit)
        _write_json(output / "manifest.json", manifest)
        for number, offset in enumerate(range(0, len(codes), chunk_size)):
            selected = codes[offset:offset + chunk_size]
            bars = repo.load_standard_bars(available_start, end, selected)
            pieces = []
            for _, stock in bars.groupby("ts_code", sort=True):
                features = build_features(stock)
                pieces.append(features.loc[features.trade_date >= start].reset_index(drop=True))
            if pieces:
                part = pd.concat(pieces, ignore_index=True)
                path = output / "features" / f"part-{number:04d}.parquet"
                part.to_parquet(path, index=False)
                manifest["parts"].append(dict(path=path.relative_to(output).as_posix(), rows=len(part), sha256=sha256_file(path)))
                manifest["features"]["rows"] += len(part)
                manifest["features"]["eligible_rows"] += int(part.research_eligible.sum())
                for field in ("entry_naked", "entry_basic", "entry_strong"):
                    manifest["features"][field] += int(part[field].sum())
            manifest["codes_processed"] = min(offset + chunk_size, len(codes))
            manifest["elapsed_seconds"] = round(time.monotonic() - timer, 3)
            _write_json(output / "manifest.json", manifest)
            print(json.dumps({"phase": "features", "codes": manifest["codes_processed"], "total": len(codes), "rows": manifest["features"]["rows"], "seconds": manifest["elapsed_seconds"]}), flush=True)
        if sha256_file(database) != source_hash or (wal.exists() and wal.stat().st_size):
            raise RuntimeError("source changed during build; bundle is not certified")
        manifest["status"] = "complete"
        manifest["audit_sha256"] = sha256_file(output / "source_audit.json")
        manifest["elapsed_seconds"] = round(time.monotonic() - timer, 3)
        _write_json(output / "manifest.json", manifest)
        return manifest
    except Exception as error:
        if output.is_dir() and "manifest" in locals():
            manifest.update(status="failed", error=f"{type(error).__name__}: {error}")
            _write_json(output / "manifest.json", manifest)
        raise
    finally:
        repo.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", type=Path, default=ROOT / "data/quant/quant.duckdb")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--start", type=date.fromisoformat, default=date(2016, 1, 4))
    parser.add_argument("--end", type=date.fromisoformat)
    parser.add_argument("--chunk-size", type=int, default=64)
    parser.add_argument("--limit-codes", type=int)
    args = parser.parse_args()
    result = build_input_bundle(args.database, args.output, start=args.start, end=args.end, chunk_size=args.chunk_size, limit_codes=args.limit_codes)
    print(json.dumps({"status": result["status"], "features": result["features"], "seconds": result["elapsed_seconds"]}), flush=True)


if __name__ == "__main__":
    main()
