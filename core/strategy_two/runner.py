"""Bounded 13-policy target event runner; matches must already be frozen."""
from __future__ import annotations

import argparse
from dataclasses import asdict
from datetime import date
import importlib.metadata
import json
from pathlib import Path
import shutil
import time

import duckdb
import pandas as pd

from core.quant.data.repository import QuantRepository
from core.strategy_two.costs import HistoricalCostSchedule
from core.strategy_two.events import StockReplay
from core.strategy_two.inputs import ROOT, _write_json, sha256_file
from core.strategy_two.verify import verify_bundle


def policy_specs():
    policies = [dict(id=f"{name}_h{h}", entry_field=f"entry_{name}", horizon=h, exit_mode="fixed")
                for name in ("naked", "basic", "strong") for h in (2,5,10,20)]
    policies.append(dict(id="basic_non_red", entry_field="entry_basic", horizon=5, exit_mode="first_non_red"))
    return policies


def run_targets(database: Path, bundle: Path, matches: Path, output: Path, *, policies=None, max_codes=None):
    registered = {p["id"]:p for p in policy_specs()}
    policies = list(registered) if policies is None else list(policies)
    if not policies or len(set(policies)) != len(policies) or set(policies)-set(registered):
        raise ValueError("invalid or unregistered policy")
    if max_codes is not None and max_codes <= 0:
        raise ValueError("max_codes must be positive")
    database, bundle, matches, output = (Path(p).resolve() for p in (database,bundle,matches,output))
    if output.exists():
        raise FileExistsError(output)
    source = json.loads((bundle / "manifest.json").read_text(encoding="utf-8"))
    matching = json.loads((matches / "manifest.json").read_text(encoding="utf-8"))
    protocol_path = ROOT / "research/backtests/2026-10-22-strategy-two-brick/EVENT_PROTOCOL.md"
    if matching["status"] != "complete" or matching["input_manifest_sha256"] != sha256_file(bundle / "manifest.json"):
        raise ValueError("matching must be complete and bound to these inputs before labels")
    if matching["protocol_sha256"] != sha256_file(protocol_path):
        raise ValueError("protocol changed after matching")
    for part in matching["parts"]:
        if sha256_file(matches / part["path"]) != part["sha256"]:
            raise ValueError("matching part hash mismatch")
    verify_bundle(database,bundle,output/"input-validation")
    timer = time.monotonic()
    connection = duckdb.connect()
    paths = [str(bundle / p["path"]) for p in source["parts"]]
    calendar = [r[0] for r in connection.execute("SELECT DISTINCT trade_date FROM read_parquet(?) ORDER BY 1",[paths]).fetchall()]
    connection.close()
    if len(calendar)<22:
        raise ValueError("insufficient calendar for common evaluation cutoff")
    repo = QuantRepository(database,read_only=True)
    try:
        actions = repo.load_corporate_actions(calendar[0],calendar[-1])
        actions_by_code = {code:frame.reset_index(drop=True) for code,frame in actions.groupby("ts_code",sort=False)}
        master = repo.connection.execute("SELECT ts_code,delist_date FROM security_master").df()
        delist = {row.ts_code:(None if pd.isna(row.delist_date) else pd.Timestamp(row.delist_date).date()) for row in master.itertuples(index=False)}
        manifest = dict(status="running", phase="target_events", policies=[registered[p] for p in policies],
                        diagnostic_subset=max_codes is not None, max_codes=max_codes,
                        input_manifest_sha256=sha256_file(bundle/"manifest.json"),
                        source_sha256=source["source_sha256"], matching_manifest_sha256=sha256_file(matches/"manifest.json"),
                        matching_directory=str(matches), input_bundle=str(bundle),
                        protocol_sha256=sha256_file(protocol_path), calendar=[str(d) for d in calendar],
                        evaluation_signal_end=str(calendar[-22]), costs=HistoricalCostSchedule().to_dict(),
                        versions={name:importlib.metadata.version(name) for name in ("numpy","pandas","pyarrow","duckdb","scipy")},
                        parts=[], counts={p:dict(raw_signals=0,held_skips=0,attempts=0,closed=0,rejected=0,open=0,pending_entry=0) for p in policies})
        _write_json(output/"manifest.json",manifest)
        shutil.copy2(protocol_path,output/"EVENT_PROTOCOL.md")
        processed = 0
        for index,part in enumerate(source["parts"]):
            frame = pd.read_parquet(bundle/part["path"])
            frame["trade_date"] = pd.to_datetime(frame.trade_date).dt.date
            rows = []
            for code,stock in frame.groupby("ts_code",sort=True):
                if max_codes is not None and processed>=max_codes:
                    break
                replay = StockReplay(stock,calendar,actions_by_code.get(code),delist_date=delist.get(code))
                for identity in policies:
                    spec = registered[identity]
                    events,skipped = replay.signals(spec["entry_field"],horizon=spec["horizon"],exit_mode=spec["exit_mode"])
                    count = manifest["counts"][identity]
                    count["raw_signals"] += len(events)+skipped
                    count["held_skips"] += skipped
                    count["attempts"] += len(events)
                    for event in events:
                        count["open" if event["status"].startswith("open") else event["status"]] += 1
                        rows.append(dict(policy=identity,**event))
                processed += 1
            if rows:
                path = output/f"targets-{index:04d}.parquet"
                pd.DataFrame(rows).to_parquet(path,index=False)
                manifest["parts"].append(dict(path=path.name,rows=len(rows),sha256=sha256_file(path)))
            manifest.update(codes_processed=processed,elapsed_seconds=round(time.monotonic()-timer,3))
            _write_json(output/"manifest.json",manifest)
            print(json.dumps({"phase":"target_events","codes":processed,"parts":len(manifest["parts"]),"seconds":manifest["elapsed_seconds"]}),flush=True)
            if max_codes is not None and processed>=max_codes:
                break
        if sha256_file(database)!=source["source_sha256"]:
            raise ValueError("source changed during event run")
        manifest.update(status="complete",elapsed_seconds=round(time.monotonic()-timer,3))
        _write_json(output/"manifest.json",manifest)
        return manifest
    except Exception as error:
        if "manifest" in locals():
            manifest.update(status="failed",error=f"{type(error).__name__}: {error}")
            _write_json(output/"manifest.json",manifest)
        raise
    finally:
        repo.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database",type=Path,default=ROOT/"data/quant/quant.duckdb")
    parser.add_argument("--bundle",type=Path,required=True)
    parser.add_argument("--matches",type=Path,required=True)
    parser.add_argument("--output",type=Path,required=True)
    parser.add_argument("--policies",nargs="+")
    parser.add_argument("--max-codes",type=int)
    args = parser.parse_args()
    result = run_targets(args.database,args.bundle,args.matches,args.output,policies=args.policies,max_codes=args.max_codes)
    print(json.dumps({"status":result["status"],"counts":result["counts"],"seconds":result["elapsed_seconds"]}),flush=True)


if __name__=="__main__":
    main()
