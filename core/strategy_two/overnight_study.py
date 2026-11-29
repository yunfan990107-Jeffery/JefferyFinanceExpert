"""Bounded four-condition/two-timing overnight supplement, never live trading."""
from datetime import date
import argparse
import json
from pathlib import Path
import time

import duckdb
import numpy as np
import pandas as pd

from core.quant.data.repository import QuantRepository
from core.strategy_two.analysis import block_interval,holm
from core.strategy_two.cases import json_safe
from core.strategy_two.inputs import ROOT,_write_json,sha256_file
from core.strategy_two.overnight import OvernightReplay,TIMINGS,VARIANTS,volume_price_features
from core.strategy_two.verify import verify_bundle


def specs():
    return [dict(id=f"{timing}__{variant}",timing=timing,variant=variant) for timing in TIMINGS for variant in VARIANTS]


def _register(connection,name,value):
    if isinstance(value,pd.DataFrame):
        connection.register(name,value)
    elif not value and name=="controls":
        connection.execute("CREATE TEMP VIEW controls AS SELECT * FROM targets WHERE false")
    else:
        connection.read_parquet(value).create_view(name)


def control_requests(targets,matches):
    connection = duckdb.connect()
    try:
        _register(connection,"targets",targets)
        _register(connection,"matches",matches)
        invalid = connection.execute("SELECT count(*) FROM targets WHERE timing NOT IN ('close_open','open_open') OR variant NOT IN ('base','volume','price','combined')").fetchone()[0]
        if invalid:
            raise ValueError("unregistered overnight request")
        return connection.execute("""WITH matched AS(
            SELECT t.signal_date,t.timing,m.control_0,m.control_1,m.control_2 FROM targets t JOIN matches m
            ON t.ts_code=m.ts_code AND t.signal_date=m.trade_date AND m.variant='entry_naked' WHERE m.matched)
            SELECT DISTINCT unnest([control_0,control_1,control_2]) AS ts_code,signal_date,timing
            FROM matched ORDER BY ts_code,signal_date,timing""").df()
    finally:
        connection.close()


def pair_labels(targets,matches,controls):
    connection = duckdb.connect()
    try:
        for name,value in (("targets",targets),("matches",matches),("controls",controls)):
            _register(connection,name,value)
        if connection.execute("SELECT count(*) FROM(SELECT ts_code,signal_date,timing FROM controls GROUP BY ALL HAVING count(*)>1)").fetchone()[0]:
            raise ValueError("duplicate control labels")
        def point(alias,slip,loss=False):
            open_value = "-1.0" if loss else f"{alias}.mark_return_{slip}"
            return f"CASE WHEN {alias}.status='rejected' THEN 0.0 WHEN {alias}.status='closed' THEN {alias}.return_{slip} WHEN {alias}.status LIKE 'open%' THEN {open_value} ELSE NULL END"
        outputs = []
        for slip in (10,20):
            for loss in (False,True):
                label = "loss100" if loss else "point"
                outputs.append(f"{point('t',slip,loss)} AS target_{label}_{slip}")
                outputs.append(f"({'+'.join(point('c'+str(i),slip,loss) for i in range(3))})/3.0 AS control_{label}_{slip}")
        dirty = " OR ".join(f"coalesce({alias}.{flag},false)" for alias in ("t","c0","c1","c2") for flag in ("ca_approx","feature_anomaly_recent","holding_anomaly","unmodeled_action"))
        joins = "\n".join(f"LEFT JOIN controls c{i} ON c{i}.ts_code=m.control_{i} AND c{i}.signal_date=t.signal_date AND c{i}.timing=t.timing" for i in range(3))
        return connection.execute(f"""WITH paired AS(
            SELECT t.*,coalesce(m.matched,false) AS matched,{','.join(outputs)},({dirty}) AS dirty_pair,
            (coalesce(c0.status LIKE 'open%',false) OR coalesce(c1.status LIKE 'open%',false) OR coalesce(c2.status LIKE 'open%',false)) AS control_open
            FROM targets t LEFT JOIN matches m ON t.ts_code=m.ts_code AND t.signal_date=m.trade_date AND m.variant='entry_naked'
            {joins}) SELECT *,target_point_10-control_point_10 AS increment_10,
            target_point_20-control_point_20 AS increment_20,
            target_loss100_10-control_loss100_10 AS increment_loss100_10,
            matched AND NOT dirty_pair AND NOT control_open AND status IN ('closed','rejected') AND control_point_10 IS NOT NULL AS clean_pair
            FROM paired""").df()
    finally:
        connection.close()


def _summaries(paired,calendar,cutoff,output):
    paired["signal_date"] = pd.to_datetime(paired.signal_date).dt.date
    mature = paired.loc[paired.signal_date<=cutoff]
    evaluation_calendar = [d for d in calendar if d<=cutoff]
    rows,annual,periods = [],[],[]
    def mean(values):
        values = pd.Series(values).replace([np.inf,-np.inf],np.nan).dropna()
        return None if values.empty else float(values.mean())
    for policy,group in mature.groupby("policy",sort=True):
        closed = group.loc[group.status=="closed"]
        wins = closed.loc[closed.return_10>0,"return_10"]
        losses = closed.loc[closed.return_10<0,"return_10"]
        interval = block_interval(group,evaluation_calendar,seed=20261023)
        rows.append(dict(policy=policy,attempts=len(group),closed=len(closed),win_rate=mean(closed.return_10>0),
                         mean_closed_10=mean(closed.return_10),mean_closed_20=mean(closed.return_20),
                         median_closed_10=None if closed.empty else float(closed.return_10.median()),
                         profit_factor=None if losses.empty else float(-wins.sum()/losses.sum()),
                         mean_attempt_10=mean(group.target_point_10),mean_increment_10=interval["mean"],
                         ci_low=interval["low"],ci_high=interval["high"],p_value=interval["p_value"],
                         mean_increment_20=mean(group.increment_20),matched=int(group.matched.sum()),
                         paired_observations=interval["n"],matching_coverage=float(group.matched.mean()),
                         rejected=int((group.status=="rejected").sum()),unclosed=int(group.status.str.startswith("open").sum()),
                         dirty_pairs=int(group.dirty_pair.sum()),clean_pairs=int(group.clean_pair.sum()),
                         clean_increment_10=mean(group.loc[group.clean_pair,"increment_10"]),
                         mean_loss100_10=mean(group.target_loss100_10),increment_loss100_10=mean(group.increment_loss100_10)))
        for year,part in group.groupby(pd.to_datetime(group.signal_date).dt.year):
            actual = part.loc[part.status=="closed"]
            annual.append(dict(policy=policy,year=int(year),attempts=len(part),closed=len(actual),
                               win_rate=mean(actual.return_10>0),mean_closed_10=mean(actual.return_10),
                               mean_closed_20=mean(actual.return_20),increment_10=mean(part.increment_10)))
        for name,start,end in (("2016_2020",date(2016,1,1),date(2020,12,31)),("2021_onward",date(2021,1,1),cutoff)):
            part = group.loc[group.signal_date.between(start,end)]
            stats = block_interval(part,[d for d in evaluation_calendar if start<=d<=end],seed=20261023)
            actual = part.loc[part.status=="closed"]
            periods.append(dict(policy=policy,period=name,attempts=len(part),closed=len(actual),win_rate=mean(actual.return_10>0),
                                mean_closed_10=mean(actual.return_10),mean_closed_20=mean(actual.return_20),
                                increment_10=stats["mean"],ci_low=stats["low"],ci_high=stats["high"]))
    for row,p in zip(rows,holm([row["p_value"] for row in rows],family_size=8)):
        row["p_holm_8"] = p
        row["positive_complete_years"] = sum(a["policy"]==row["policy"] and 2021<=a["year"]<=2025 and a["increment_10"] is not None and a["increment_10"]>0 for a in annual)
    paired.to_parquet(output/"paired-labels.parquet",index=False)
    for name,records in (("summary",rows),("annual",annual),("periods",periods)):
        pd.DataFrame(records).to_csv(output/f"{name}.csv",index=False)
    return rows


def run_study(database,bundle,matches,protocol,output):
    database,bundle,matches,protocol,output = (Path(p).resolve() for p in (database,bundle,matches,protocol,output))
    if output.exists():
        raise FileExistsError(output)
    source = json.loads((bundle/"manifest.json").read_text(encoding="utf-8"))
    matching = json.loads((matches/"manifest.json").read_text(encoding="utf-8"))
    if matching["status"]!="complete" or matching["input_manifest_sha256"]!=sha256_file(bundle/"manifest.json"):
        raise ValueError("input-bound frozen matches required")
    for part in matching["parts"]:
        if sha256_file(matches/part["path"])!=part["sha256"]:
            raise ValueError("frozen matching changed")
    verify_bundle(database,bundle,output/"input-validation")
    repo = QuantRepository(database,read_only=True)
    connection = duckdb.connect()
    timer = time.monotonic()
    manifest = dict(status="running",phase="targets",policies=specs(),target_parts=[],control_parts=[],counts={},
                    input_bundle=str(bundle),input_manifest_sha256=sha256_file(bundle/"manifest.json"),
                    source_sha256=source["source_sha256"],matches=str(matches),matching_manifest_sha256=sha256_file(matches/"manifest.json"),
                    protocol_sha256=sha256_file(protocol),
                    code_hashes={str(p.relative_to(ROOT)).replace('\\','/'):sha256_file(p) for p in (Path(__file__),ROOT/'core/strategy_two/overnight.py')})
    def save():
        manifest["elapsed_seconds"] = round(time.monotonic()-timer,3)
        _write_json(output/"manifest.json",json_safe(manifest))
    def part_write(rows,kind,index):
        if not rows:
            return
        path = output/f"{kind}-{index:04d}.parquet"
        pd.DataFrame(rows).to_parquet(path,index=False)
        manifest[f"{kind[:-1]}_parts"].append(dict(path=path.name,rows=len(rows),sha256=sha256_file(path)))
    try:
        inputs = [str(bundle/p["path"]) for p in source["parts"]]
        calendar = [row[0] for row in connection.execute("SELECT DISTINCT trade_date FROM read_parquet(?) ORDER BY 1",[inputs]).fetchall()]
        cutoff = calendar[-22]
        manifest.update(calendar=[str(d) for d in calendar],evaluation_signal_end=str(cutoff))
        actions = repo.load_corporate_actions(calendar[0],calendar[-1])
        actions_by_code = {code:frame for code,frame in actions.groupby("ts_code",sort=False)}
        master = repo.connection.execute("SELECT ts_code,delist_date FROM security_master").df()
        delist = {row.ts_code:None if pd.isna(row.delist_date) else pd.Timestamp(row.delist_date).date() for row in master.itertuples(index=False)}
        for index,part in enumerate(source["parts"]):
            frame = pd.read_parquet(bundle/part["path"])
            codes = list(frame.ts_code.unique())
            history = repo.connection.execute("SELECT ts_code,trade_date,vol*100.0 AS volume_shares FROM raw_daily WHERE ts_code IN (SELECT unnest(?)) AND trade_date<=? ORDER BY ts_code,trade_date",[codes,calendar[-1]]).df()
            histories = dict(tuple(history.groupby("ts_code",sort=False)))
            rows = []
            for code,stock in frame.groupby("ts_code",sort=True):
                features = volume_price_features(stock,volume_history=histories[code])
                replay = OvernightReplay(stock,calendar,actions_by_code.get(code),delist_date=delist.get(code))
                for spec in specs():
                    dates = features.loc[features[f"pv_{spec['variant']}"],"trade_date"]
                    events,skips = replay.selected(dates,timing=spec["timing"])
                    count = manifest["counts"].setdefault(spec["id"],dict(raw_signals=0,held_skips=0,attempts=0))
                    count["raw_signals"]+=len(dates);count["held_skips"]+=skips;count["attempts"]+=len(events)
                    rows.extend(dict(policy=spec["id"],variant=spec["variant"],**event) for event in events)
            part_write(rows,"targets",index)
            save()
            print(json.dumps(dict(phase="overnight_targets",parts=index+1,total=len(source["parts"]),seconds=manifest["elapsed_seconds"])),flush=True)
        targets = [str(output/p["path"]) for p in manifest["target_parts"]]
        frozen = [str(matches/p["path"]) for p in matching["parts"]]
        requests = control_requests(targets,frozen)
        requests["signal_date"] = pd.to_datetime(requests.signal_date).dt.date
        requests.to_parquet(output/"control-requests.parquet",index=False)
        manifest.update(phase="controls",requests=len(requests),requests_sha256=sha256_file(output/"control-requests.parquet"))
        tasks_by_code = dict(tuple(requests.groupby("ts_code",sort=False)))
        for index,part in enumerate(source["parts"]):
            rows = []
            for code,stock in pd.read_parquet(bundle/part["path"]).groupby("ts_code",sort=True):
                if code not in tasks_by_code:
                    continue
                replay = OvernightReplay(stock,calendar,actions_by_code.get(code),delist_date=delist.get(code))
                for task in tasks_by_code[code].itertuples(index=False):
                    rows.append(replay.label(task.signal_date,timing=task.timing))
            part_write(rows,"controls",index)
            save()
            print(json.dumps(dict(phase="overnight_controls",parts=index+1,total=len(source["parts"]),seconds=manifest["elapsed_seconds"])),flush=True)
        if sum(p["rows"] for p in manifest["control_parts"])!=len(requests):
            raise ValueError("control request coverage failed")
        controls = [str(output/p["path"]) for p in manifest["control_parts"]]
        manifest["phase"] = "evaluation";save()
        paired = pair_labels(targets,frozen,controls)
        manifest["summary"] = _summaries(paired,calendar,cutoff,output)
        if sha256_file(database)!=source["source_sha256"] or sha256_file(protocol)!=manifest["protocol_sha256"]:
            raise ValueError("source/protocol changed during run")
        manifest["outputs"] = {name:sha256_file(output/name) for name in ("paired-labels.parquet","summary.csv","annual.csv","periods.csv")}
        manifest.update(status="complete",phase="done");save()
        return manifest
    except Exception as error:
        manifest.update(status="failed",error=f"{type(error).__name__}: {error}");save()
        raise
    finally:
        repo.close();connection.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database",type=Path,default=ROOT/"data/quant/quant.duckdb")
    parser.add_argument("--bundle",type=Path,default=ROOT/"data/strategy_two/2026-10-22-brick-v1")
    parser.add_argument("--matches",type=Path,default=ROOT/"research/backtests/2026-10-22-strategy-two-brick/matches-v1")
    parser.add_argument("--protocol",type=Path,default=ROOT/"research/backtests/2026-10-22-strategy-two-brick/overnight-2026-10-23/PROTOCOL.md")
    parser.add_argument("--output",type=Path,required=True)
    args = parser.parse_args()
    result = run_study(args.database,args.bundle,args.matches,args.protocol,args.output)
    print(json.dumps(dict(status=result["status"],seconds=result["elapsed_seconds"],summary=json_safe(result["summary"])),ensure_ascii=False),flush=True)


if __name__=="__main__":
    main()
