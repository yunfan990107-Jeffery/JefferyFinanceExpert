"""Evaluation-only exit comparison on a fixed H20 actual-entry cohort."""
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


def common_entry_requests(targets):
    connection = duckdb.connect()
    try:
        if isinstance(targets,pd.DataFrame):
            connection.register("targets",targets)
        else:
            connection.read_parquet(targets).create_view("targets")
        connection.register("specs",pd.DataFrame(policy_specs()))
        return connection.execute("""SELECT s.id AS policy,t.ts_code,t.signal_date,s.horizon,s.exit_mode,
            b.entry_field AS variant FROM targets t JOIN specs b ON t.policy=b.id
            JOIN specs s ON s.entry_field=b.entry_field
            WHERE b.horizon=20 AND t.entry_quantity>0
            ORDER BY ts_code,signal_date,policy""").df()
    finally:
        connection.close()


def run_cohort(database: Path,bundle: Path,targets: Path,output: Path):
    database,bundle,targets,output = (Path(p).resolve() for p in (database,bundle,targets,output))
    if output.exists():
        raise FileExistsError(output)
    target = json.loads((targets/"manifest.json").read_text(encoding="utf-8"))
    source = json.loads((bundle/"manifest.json").read_text(encoding="utf-8"))
    if target["status"]!="complete" or target["input_manifest_sha256"]!=sha256_file(bundle/"manifest.json"):
        raise ValueError("completed input-bound targets required")
    for part in target["parts"]:
        if sha256_file(targets/part["path"])!=part["sha256"]:
            raise ValueError("target part hash mismatch")
    verify_bundle(database,bundle,output/"input-validation")
    requests = common_entry_requests([str(targets/p["path"]) for p in target["parts"]])
    requests["signal_date"] = pd.to_datetime(requests.signal_date).dt.date
    requests.to_parquet(output/"requests.parquet",index=False)
    tasks_by_code = dict(tuple(requests.groupby("ts_code",sort=False)))
    manifest = dict(status="running",kind="paired_exit_diagnostic_not_dynamic_account",rows=0,parts=[],
                    target_manifest_sha256=sha256_file(targets/"manifest.json"),
                    input_manifest_sha256=sha256_file(bundle/"manifest.json"),
                    requests_sha256=sha256_file(output/"requests.parquet"),requests=len(requests))
    _write_json(output/"manifest.json",manifest)
    timer = time.monotonic()
    repo = QuantRepository(database,read_only=True)
    try:
        calendar = [date.fromisoformat(d) for d in target["calendar"]]
        actions = repo.load_corporate_actions(calendar[0],calendar[-1])
        actions_by_code = {code:frame.reset_index(drop=True) for code,frame in actions.groupby("ts_code",sort=False)}
        master = repo.connection.execute("SELECT ts_code,delist_date FROM security_master").df()
        delist = {row.ts_code:(None if pd.isna(row.delist_date) else pd.Timestamp(row.delist_date).date()) for row in master.itertuples(index=False)}
        for index,part in enumerate(source["parts"]):
            rows = []
            for code,stock in pd.read_parquet(bundle/part["path"]).groupby("ts_code",sort=True):
                if code not in tasks_by_code:
                    continue
                replay = StockReplay(stock,calendar,actions_by_code.get(code),delist_date=delist.get(code))
                for task in tasks_by_code[code].itertuples(index=False):
                    rows.append(dict(policy=task.policy,variant=task.variant,
                                     **replay.event(task.signal_date,horizon=int(task.horizon),exit_mode=task.exit_mode)))
            if rows:
                path = output/f"cohort-{index:04d}.parquet"
                pd.DataFrame(rows).to_parquet(path,index=False)
                manifest["parts"].append(dict(path=path.name,rows=len(rows),sha256=sha256_file(path)))
                manifest["rows"] += len(rows)
            manifest["elapsed_seconds"] = round(time.monotonic()-timer,3)
            _write_json(output/"manifest.json",manifest)
            print(json.dumps(dict(phase="common_entry_exits",rows=manifest["rows"],total=len(requests),seconds=manifest["elapsed_seconds"])),flush=True)
        if manifest["rows"]!=len(requests) or sha256_file(database)!=source["source_sha256"]:
            raise ValueError("cohort coverage/source identity failed")
        paths = [str(output/p["path"]) for p in manifest["parts"]]
        connection = duckdb.connect()
        try:
            cutoff = date.fromisoformat(target["evaluation_signal_end"])
            connection.read_parquet(paths).create_view("events")
            summary = connection.execute("""WITH valued AS(
                SELECT *,CASE WHEN status='closed' THEN return_10 WHEN status LIKE 'open%' THEN mark_return_10 ELSE NULL END AS roi
                FROM events WHERE signal_date<=?), paired AS(
                SELECT e.*,b.roi AS baseline_h20 FROM valued e JOIN valued b
                    ON e.variant=b.variant AND e.ts_code=b.ts_code AND e.signal_date=b.signal_date AND b.horizon=20)
                SELECT policy,count(*) AS entries,count_if(status='closed') AS closed,
                    count_if(status LIKE 'open%') AS unclosed,avg(roi) AS mean_point,
                    avg(CASE WHEN status='closed' THEN CAST(return_10>0 AS DOUBLE) END) AS closed_win_rate,
                    avg(roi-baseline_h20) AS paired_delta_h20,avg(holding_days) AS mean_holding_days
                FROM paired GROUP BY policy ORDER BY policy""",[cutoff]).df()
        finally:
            connection.close()
        summary.to_csv(output/"summary.csv",index=False)
        manifest.update(status="complete",evaluation_signal_end=str(cutoff),summary_sha256=sha256_file(output/"summary.csv"))
        _write_json(output/"manifest.json",manifest)
        return manifest
    except Exception as error:
        manifest.update(status="failed",error=f"{type(error).__name__}: {error}")
        _write_json(output/"manifest.json",manifest)
        raise
    finally:
        repo.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database",type=Path,default=ROOT/"data/quant/quant.duckdb")
    parser.add_argument("--bundle",type=Path,required=True)
    parser.add_argument("--targets",type=Path,required=True)
    parser.add_argument("--output",type=Path,required=True)
    args = parser.parse_args()
    result = run_cohort(args.database,args.bundle,args.targets,args.output)
    print(json.dumps(dict(status=result["status"],rows=result["rows"])),flush=True)


if __name__=="__main__":
    main()
