"""Replay matched counterfactuals without outcome-driven control replacement."""
from __future__ import annotations

import argparse
from datetime import date
import json
from pathlib import Path
import time

import duckdb
import pandas as pd

from core.quant.data.repository import QuantRepository
from core.strategy_two.events import StockReplay
from core.strategy_two.inputs import ROOT, _write_json, sha256_file
from core.strategy_two.runner import policy_specs
from core.strategy_two.verify import verify_bundle


def build_control_requests(targets, matches):
    """Inputs may be small test DataFrames or the immutable parquet paths."""
    connection = duckdb.connect()
    try:
        if isinstance(targets,pd.DataFrame):
            connection.register("target_events",targets)
        else:
            connection.read_parquet(targets).create_view("target_events")
        if isinstance(matches,pd.DataFrame):
            connection.register("frozen_matches",matches)
        else:
            connection.read_parquet(matches).create_view("frozen_matches")
        specs = pd.DataFrame(policy_specs())
        connection.register("specs",specs)
        unknown = connection.execute("SELECT DISTINCT policy FROM target_events EXCEPT SELECT id FROM specs").fetchall()
        if unknown:
            raise ValueError("unknown policy in target events")
        return connection.execute("""WITH pairs AS(
            SELECT t.signal_date,s.horizon,s.exit_mode,m.control_0,m.control_1,m.control_2
            FROM target_events t JOIN specs s ON t.policy=s.id
            JOIN frozen_matches m ON t.ts_code=m.ts_code AND t.signal_date=m.trade_date AND s.entry_field=m.variant
            WHERE m.matched), requests AS(
            SELECT unnest([control_0,control_1,control_2]) AS ts_code,signal_date,horizon,exit_mode FROM pairs)
            SELECT DISTINCT ts_code,signal_date,horizon,exit_mode FROM requests WHERE ts_code IS NOT NULL
            ORDER BY ts_code,signal_date,horizon,exit_mode""").df()
    finally:
        connection.close()


def run_controls(database: Path,bundle: Path,targets: Path,output: Path):
    database,bundle,targets,output = (Path(p).resolve() for p in (database,bundle,targets,output))
    if output.exists():
        raise FileExistsError(output)
    target = json.loads((targets/"manifest.json").read_text(encoding="utf-8"))
    source = json.loads((bundle/"manifest.json").read_text(encoding="utf-8"))
    matches = Path(target["matching_directory"])
    matching = json.loads((matches/"manifest.json").read_text(encoding="utf-8"))
    if target["status"]!="complete" or target["input_manifest_sha256"]!=sha256_file(bundle/"manifest.json"):
        raise ValueError("target run must be complete and bound to inputs")
    if sha256_file(matches/"manifest.json")!=target["matching_manifest_sha256"]:
        raise ValueError("frozen matching changed")
    for root,entries in ((targets,target["parts"]),(matches,matching["parts"])):
        for part in entries:
            if sha256_file(root/part["path"])!=part["sha256"]:
                raise ValueError("event/match part hash mismatch")
    verify_bundle(database,bundle,output/"input-validation")
    timer = time.monotonic()
    requests = build_control_requests([str(targets/p["path"]) for p in target["parts"]],
                                      [str(matches/p["path"]) for p in matching["parts"]])
    requests["signal_date"] = pd.to_datetime(requests.signal_date).dt.date
    request_path = output/"control-requests.parquet"
    requests.to_parquet(request_path,index=False)
    n_requests = len(requests)
    del requests
    manifest = dict(status="running",phase="control_events",requests=n_requests,rows=0,parts=[],
                    input_bundle=str(bundle),target_run=str(targets),target_manifest_sha256=sha256_file(targets/"manifest.json"),
                    matching_manifest_sha256=target["matching_manifest_sha256"],source_sha256=source["source_sha256"],
                    requests_sha256=sha256_file(request_path),counts={})
    _write_json(output/"manifest.json",manifest)
    repo = QuantRepository(database,read_only=True)
    connection = duckdb.connect()
    try:
        calendar = [date.fromisoformat(d) for d in target["calendar"]]
        actions = repo.load_corporate_actions(calendar[0],calendar[-1])
        actions_by_code = {code:frame.reset_index(drop=True) for code,frame in actions.groupby("ts_code",sort=False)}
        master = repo.connection.execute("SELECT ts_code,delist_date FROM security_master").df()
        delist = {row.ts_code:(None if pd.isna(row.delist_date) else pd.Timestamp(row.delist_date).date()) for row in master.itertuples(index=False)}
        for index,part in enumerate(source["parts"]):
            frame = pd.read_parquet(bundle/part["path"])
            codes = list(frame.ts_code.unique())
            tasks = connection.execute("SELECT * FROM read_parquet(?) WHERE ts_code IN (SELECT unnest(?))",[str(request_path),codes]).df()
            if tasks.empty:
                continue
            tasks["signal_date"] = pd.to_datetime(tasks.signal_date).dt.date
            by_code = dict(tuple(tasks.groupby("ts_code",sort=False)))
            rows = []
            for code,stock in frame.groupby("ts_code",sort=True):
                if code not in by_code:
                    continue
                replay = StockReplay(stock,calendar,actions_by_code.get(code),delist_date=delist.get(code))
                for task in by_code[code].itertuples(index=False):
                    event = replay.event(task.signal_date,horizon=int(task.horizon),exit_mode=task.exit_mode)
                    rows.append(event)
                    state = event["status"]
                    manifest["counts"][state] = manifest["counts"].get(state,0)+1
            path = output/f"controls-{index:04d}.parquet"
            pd.DataFrame(rows).to_parquet(path,index=False)
            manifest["parts"].append(dict(path=path.name,rows=len(rows),sha256=sha256_file(path)))
            manifest["rows"] += len(rows)
            manifest["elapsed_seconds"] = round(time.monotonic()-timer,3)
            _write_json(output/"manifest.json",manifest)
            print(json.dumps({"phase":"control_events","rows":manifest["rows"],"total":n_requests,"seconds":manifest["elapsed_seconds"]}),flush=True)
        if manifest["rows"]!=n_requests or sha256_file(database)!=source["source_sha256"]:
            raise ValueError("control request coverage/source identity failed")
        manifest.update(status="complete",elapsed_seconds=round(time.monotonic()-timer,3))
        _write_json(output/"manifest.json",manifest)
        return manifest
    except Exception as error:
        manifest.update(status="failed",error=f"{type(error).__name__}: {error}")
        _write_json(output/"manifest.json",manifest)
        raise
    finally:
        connection.close()
        repo.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database",type=Path,default=ROOT/"data/quant/quant.duckdb")
    parser.add_argument("--bundle",type=Path,required=True)
    parser.add_argument("--targets",type=Path,required=True)
    parser.add_argument("--output",type=Path,required=True)
    args = parser.parse_args()
    result = run_controls(args.database,args.bundle,args.targets,args.output)
    print(json.dumps({"status":result["status"],"rows":result["rows"],"counts":result["counts"],"seconds":result["elapsed_seconds"]}),flush=True)


if __name__=="__main__":
    main()
