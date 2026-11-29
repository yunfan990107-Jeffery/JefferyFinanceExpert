"""Retrospective examples and exact fill replay, never input to selection."""
from __future__ import annotations

import argparse
from datetime import date
import json
import math
from pathlib import Path

import duckdb
import numpy as np
import pandas as pd

from core.quant.data.repository import QuantRepository
from core.strategy_two.events import StockReplay
from core.strategy_two.inputs import ROOT, _write_json, sha256_file


def json_safe(value):
    if isinstance(value,dict):
        return {key:json_safe(item) for key,item in value.items()}
    if isinstance(value,(list,tuple)):
        return [json_safe(item) for item in value]
    if isinstance(value,np.generic):
        return json_safe(value.item())
    if value is None or pd.isna(value):
        return None
    if isinstance(value,float) and not math.isfinite(value):
        return None
    return value


def assert_same_event(expected,actual):
    for field in ("status","entry_quantity","entry_date","exit_date"):
        left,right = expected[field],actual[field]
        if pd.isna(left) and pd.isna(right):
            continue
        if str(left)!=str(right):
            raise ValueError(f"case replay drift: {field}")
    for field in ("return_10","return_20","mark_return_10","mark_return_20"):
        left,right = expected[field],actual[field]
        if pd.isna(left) and pd.isna(right):
            continue
        if not math.isclose(float(left),float(right),rel_tol=1e-10,abs_tol=1e-10):
            raise ValueError(f"case replay drift: {field}")


def run_cases(database: Path,bundle: Path,targets: Path,output: Path):
    database,bundle,targets,output = (Path(p).resolve() for p in (database,bundle,targets,output))
    if output.exists():
        raise FileExistsError(output)
    target = json.loads((targets/"manifest.json").read_text(encoding="utf-8"))
    source = json.loads((bundle/"manifest.json").read_text(encoding="utf-8"))
    if target["status"]!="complete" or target["input_manifest_sha256"]!=sha256_file(bundle/"manifest.json") or sha256_file(database)!=source["source_sha256"]:
        raise ValueError("case input identities do not match")
    for root,entries in ((targets,target["parts"]),(bundle,source["parts"])):
        for part in entries:
            if sha256_file(root/part["path"])!=part["sha256"]:
                raise ValueError("case input part hash mismatch")
    connection = duckdb.connect()
    repo = QuantRepository(database,read_only=True)
    try:
        connection.read_parquet([str(targets/p["path"]) for p in target["parts"]]).create_view("events")
        cutoff = date.fromisoformat(target["evaluation_signal_end"])
        examples = []
        definitions = [
            ("largest_closed_gain","status='closed'","return_10 DESC"),
            ("largest_closed_loss","status='closed'","return_10 ASC"),
            ("near_breakeven","status='closed'","abs(return_10) ASC"),
            ("flagged_example","status='closed' AND (holding_anomaly OR unmodeled_action OR feature_anomaly_recent)","signal_date,ts_code"),
            ("unclosed_example","status LIKE 'open%'","signal_date,ts_code"),
        ]
        calendar = [date.fromisoformat(d) for d in target["calendar"]]
        actions = repo.load_corporate_actions(calendar[0],calendar[-1])
        paths = [str(bundle/p["path"]) for p in source["parts"]]
        for reason,condition,order in definitions:
            chosen = connection.execute(f"SELECT * FROM events WHERE policy='basic_h5' AND signal_date<=? AND {condition} ORDER BY {order} LIMIT 1",[cutoff]).df()
            if chosen.empty:
                continue
            expected = chosen.iloc[0].to_dict()
            code = expected["ts_code"]
            signal = pd.Timestamp(expected["signal_date"]).date()
            bars = connection.execute("SELECT * FROM read_parquet(?) WHERE ts_code=? ORDER BY trade_date",[paths,code]).df()
            delisted = repo.connection.execute("SELECT delist_date FROM security_master WHERE ts_code=?",[code]).fetchone()[0]
            delisted = None if pd.isna(delisted) else pd.Timestamp(delisted).date()
            replay = StockReplay(bars,calendar,actions.loc[actions.ts_code==code],delist_date=delisted)
            actual = replay.event(signal,horizon=5,include_trace=True)
            expected["entry_date"] = None if pd.isna(expected["entry_date"]) else pd.Timestamp(expected["entry_date"]).date()
            expected["exit_date"] = None if pd.isna(expected["exit_date"]) else pd.Timestamp(expected["exit_date"]).date()
            assert_same_event(expected,actual)
            bars["trade_date"] = pd.to_datetime(bars.trade_date).dt.date
            signal_bar = bars.loc[bars.trade_date==signal].iloc[0]
            examples.append(dict(reason=reason,event=actual,signal_context={
                field:signal_bar[field] for field in ("close","continuous_close","brick_value","close_above_yellow","strength","is_red","volume_shares","trend20","vol20")
            }))
        if sha256_file(database)!=source["source_sha256"]:
            raise ValueError("source changed during case replay")
        output.mkdir(parents=True,exist_ok=False)
        result = dict(status="pass",kind="retrospective_examples_not_strategy_selection",policy="basic_h5",
                      evaluation_signal_end=str(cutoff),target_manifest_sha256=sha256_file(targets/"manifest.json"),
                      cases=examples)
        result = json_safe(result)
        _write_json(output/"cases.json",result)
        return result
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
    result = run_cases(args.database,args.bundle,args.targets,args.output)
    print(json.dumps(dict(status=result["status"],cases=len(result["cases"])),ensure_ascii=False),flush=True)


if __name__=="__main__":
    main()
