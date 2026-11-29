"""Evaluation-only paired outcomes and date-block inference; never features."""
from __future__ import annotations

import argparse
from datetime import date
import json
from pathlib import Path

import duckdb
import numpy as np
import pandas as pd

from core.strategy_two.inputs import _write_json, sha256_file
from core.strategy_two.runner import policy_specs


def paired_events(targets,matches,controls):
    connection = duckdb.connect()
    try:
        for name,value in (("targets",targets),("matches",matches),("controls",controls)):
            if isinstance(value,pd.DataFrame):
                connection.register(name,value)
            else:
                connection.read_parquet(value).create_view(name)
        duplicate = connection.execute("""SELECT count(*) FROM(
            SELECT ts_code,signal_date,horizon,exit_mode FROM controls GROUP BY ALL HAVING count(*)>1)""").fetchone()[0]
        if duplicate:
            raise ValueError("duplicate control event labels")
        specs = pd.DataFrame(policy_specs())
        connection.register("specs",specs)
        def point(alias,slip):
            return f"CASE WHEN {alias}.status='rejected' THEN 0.0 WHEN {alias}.status='closed' THEN {alias}.return_{slip} WHEN {alias}.status LIKE 'open%' THEN {alias}.mark_return_{slip} ELSE NULL END"
        def loss100(alias,slip):
            return f"CASE WHEN {alias}.status LIKE 'open%' THEN -1.0 ELSE {point(alias,slip)} END"
        flags = ["ca_approx","feature_anomaly_recent","holding_anomaly","unmodeled_action"]
        dirty = " OR ".join(f"coalesce({alias}.{flag},false)" for alias in ["t","c0","c1","c2"] for flag in flags)
        joins = "\n".join(f"LEFT JOIN controls c{i} ON c{i}.ts_code=m.control_{i} AND c{i}.signal_date=t.signal_date AND c{i}.horizon=s.horizon AND c{i}.exit_mode=s.exit_mode" for i in range(3))
        returns = ",\n".join(f"{point('t',slip)} AS target_point_{slip}, ({'+'.join(point('c'+str(i),slip) for i in range(3))})/3.0 AS control_point_{slip}" for slip in (10,20))
        sensitivities = ",\n".join(f"{loss100('t',slip)} AS target_loss100_{slip}, ({'+'.join(loss100('c'+str(i),slip) for i in range(3))})/3.0 AS control_loss100_{slip}" for slip in (10,20))
        return connection.execute(f"""WITH joined AS(
            SELECT t.policy,t.ts_code,t.signal_date,t.status AS target_status,t.entry_quantity,
                coalesce(m.matched,false) AS matched,{returns},{sensitivities},({dirty}) AS dirty_pair,
                t.status LIKE 'open%' AS target_open,
                (coalesce(c0.status LIKE 'open%',false) OR coalesce(c1.status LIKE 'open%',false) OR coalesce(c2.status LIKE 'open%',false)) AS control_open
            FROM targets t JOIN specs s ON t.policy=s.id
            LEFT JOIN matches m ON m.ts_code=t.ts_code AND m.trade_date=t.signal_date AND m.variant=s.entry_field
            {joins})
            SELECT *,target_point_10-control_point_10 AS increment_10,
                target_point_20-control_point_20 AS increment_20,
                target_loss100_10-control_loss100_10 AS increment_loss100_10,
                target_loss100_20-control_loss100_20 AS increment_loss100_20,
                matched AND NOT dirty_pair AND NOT target_open AND NOT control_open
                    AND control_point_10 IS NOT NULL AS clean_pair
            FROM joined ORDER BY policy,signal_date,ts_code""").df()
    finally:
        connection.close()


def block_interval(events,calendar,*,n_resamples=2000,block_size=20,seed=20261022):
    values = events[["signal_date","increment_10"]].replace([np.inf,-np.inf],np.nan).dropna()
    if values.empty:
        return dict(mean=None,low=None,high=None,p_value=1.0,n=0)
    daily = values.groupby("signal_date").increment_10.agg(["sum","count"]).reindex(calendar,fill_value=0)
    sums,counts = daily["sum"].to_numpy(dtype=float),daily["count"].to_numpy(dtype=float)
    n = len(calendar)
    generator = np.random.default_rng(seed)
    starts = generator.integers(0,n,size=(n_resamples,int(np.ceil(n/block_size))))
    indices = ((starts[:,:,None]+np.arange(block_size)) % n).reshape(n_resamples,-1)[:,:n]
    numerators = sums[indices].sum(axis=1)
    denominators = counts[indices].sum(axis=1)
    means = numerators[denominators>0]/denominators[denominators>0]
    low,high = np.quantile(means,[0.025,0.975])
    p = min(1.0,2.0*(min(np.sum(means<=0),np.sum(means>=0))+1)/(len(means)+1))
    return dict(mean=float(sums.sum()/counts.sum()),low=float(low),high=float(high),p_value=float(p),n=len(values))


def holm(p_values,*,family_size=13):
    if len(p_values)>family_size:
        raise ValueError("more tests than registered family")
    order = np.argsort(p_values,kind="stable")
    result = np.ones(len(p_values))
    previous = 0.0
    for rank,index in enumerate(order):
        previous = max(previous,min(1.0,float(p_values[index])*(family_size-rank)))
        result[index] = previous
    return list(result)


def write_report(targets: Path,controls: Path,output: Path):
    targets,controls,output = (Path(p).resolve() for p in (targets,controls,output))
    if output.exists():
        raise FileExistsError(output)
    target = json.loads((targets/"manifest.json").read_text(encoding="utf-8"))
    control = json.loads((controls/"manifest.json").read_text(encoding="utf-8"))
    if target["status"]!="complete" or control["status"]!="complete" or control["target_manifest_sha256"]!=sha256_file(targets/"manifest.json"):
        raise ValueError("completed, identity-bound target/control runs required")
    matches = Path(target["matching_directory"])
    matching = json.loads((matches/"manifest.json").read_text(encoding="utf-8"))
    if sha256_file(matches/"manifest.json") != target["matching_manifest_sha256"] or control["matching_manifest_sha256"] != target["matching_manifest_sha256"]:
        raise ValueError("frozen matching manifest changed")
    paths = []
    for root,entries in ((targets,target["parts"]),(matches,matching["parts"]),(controls,control["parts"])):
        current = []
        for part in entries:
            if sha256_file(root/part["path"])!=part["sha256"]:
                raise ValueError("evaluation input hash mismatch")
            current.append(str(root/part["path"]))
        paths.append(current)
    if not paths[2]:
        raise ValueError("no matched control labels; evidence insufficient")
    paired = paired_events(*paths)
    paired["signal_date"] = pd.to_datetime(paired.signal_date).dt.date
    cutoff = date.fromisoformat(target["evaluation_signal_end"])
    evaluation = paired.loc[paired.signal_date<=cutoff].copy()
    calendar = [date.fromisoformat(day) for day in target["calendar"] if day<=str(cutoff)]
    rows,annual,periods = [],[],[]
    def mean(values):
        values = pd.Series(values).replace([np.inf,-np.inf],np.nan).dropna()
        return None if values.empty else float(values.mean())
    for policy,group in evaluation.groupby("policy",sort=True):
        interval = block_interval(group,calendar)
        closed = group.loc[(group.target_status=="closed") & (group.entry_quantity>0)]
        clean = group.loc[group.clean_pair]
        wins = closed.loc[closed.target_point_10>0,"target_point_10"]
        losses = closed.loc[closed.target_point_10<0,"target_point_10"]
        row = dict(policy=policy,attempts=len(group),matched=int(group.matched.sum()),
                   matching_coverage=float(group.matched.mean()),paired_observations=interval["n"],
                   closed_trades=len(closed),win_rate=mean(closed.target_point_10>0),mean_closed_trade=mean(closed.target_point_10),
                   mean_attempt_point=mean(group.target_point_10),mean_increment_10=interval["mean"],
                   mean_control_point=mean(group.control_point_10),
                   payoff_ratio=None if losses.empty or wins.empty else float(-wins.mean()/losses.mean()),
                   profit_factor=None if losses.empty else float(-wins.sum()/losses.sum()),
                   closed_p01=None if closed.empty else float(closed.target_point_10.quantile(0.01)),
                   closed_p05=None if closed.empty else float(closed.target_point_10.quantile(0.05)),
                   mean_closed_without_top1pct=None if closed.empty else mean(closed.loc[closed.target_point_10<=closed.target_point_10.quantile(0.99),"target_point_10"]),
                   ci_low=interval["low"],ci_high=interval["high"],p_value=interval["p_value"],
                   mean_increment_20=mean(group.increment_20),clean_pairs=len(clean),clean_increment_10=mean(clean.increment_10),
                   mean_attempt_loss100_10=mean(group.target_loss100_10),
                   increment_loss100_10=mean(group.increment_loss100_10),
                   increment_loss100_20=mean(group.increment_loss100_20),
                   target_open=int(group.target_open.sum()),control_open_cases=int(group.control_open.sum()),
                   dirty_pairs=int(group.dirty_pair.sum()),rejected=int((group.target_status=="rejected").sum()))
        for year,year_group in group.groupby(pd.to_datetime(group.signal_date).dt.year):
            annual.append(dict(policy=policy,year=int(year),attempts=len(year_group),increment_10=mean(year_group.increment_10),increment_20=mean(year_group.increment_20)))
        for name,start,end in (("2016_2020","2016-01-01","2020-12-31"),("2021_onward","2021-01-01",str(cutoff))):
            period = group.loc[group.signal_date.between(date.fromisoformat(start),date.fromisoformat(end))]
            period_calendar = [d for d in calendar if start<=str(d)<=end]
            stats = block_interval(period,period_calendar)
            periods.append(dict(policy=policy,period=name,attempts=len(period),mean_point=mean(period.target_point_10),
                                mean_increment_10=stats["mean"],ci_low=stats["low"],ci_high=stats["high"],
                                p_value=stats["p_value"],mean_increment_20=mean(period.increment_20)))
        rows.append(row)
    for row,value in zip(rows,holm([row["p_value"] for row in rows])):
        row["p_holm_13"] = value
        row["positive_complete_years_2021_2025"] = sum(a["policy"]==row["policy"] and 2021<=a["year"]<=2025 and a["increment_10"] is not None and a["increment_10"]>0 for a in annual)
    output.mkdir(parents=True,exist_ok=False)
    paired.to_parquet(output/"paired-events.parquet",index=False)
    pd.DataFrame(rows).to_csv(output/"summary.csv",index=False)
    pd.DataFrame(annual).to_csv(output/"annual.csv",index=False)
    for name in ("2016_2020","2021_onward"):
        current = [row for row in periods if row["period"]==name]
        for row,value in zip(current,holm([row["p_value"] for row in current])):
            row["p_holm_13"] = value
    pd.DataFrame(periods).to_csv(output/"periods.csv",index=False)
    connection = duckdb.connect()
    try:
        connection.read_parquet(paths[1]).create_view("frozen_matches")
        profile = connection.execute("""SELECT variant,year(trade_date) AS year,count(*) AS raw_cases,
            count_if(matched) AS matched,avg(CAST(matched AS DOUBLE)) AS coverage,
            quantile_cont(CASE WHEN matched THEN max_rank_gap END,0.5) AS median_max_rank_gap,
            quantile_cont(CASE WHEN matched THEN max_rank_gap END,0.95) AS p95_max_rank_gap,
            max(CASE WHEN matched THEN max_rank_gap END) AS max_rank_gap
            FROM frozen_matches GROUP BY GROUPING SETS ((variant,year(trade_date)),(variant))
            ORDER BY variant,year NULLS FIRST""").df()
    finally:
        connection.close()
    profile.to_csv(output/"matching-profile.csv",index=False)
    manifest = dict(status="complete",kind="outcome_evaluation_only_not_features",evaluation_signal_end=str(cutoff),
                    targets=str(targets),controls=str(controls),target_manifest_sha256=sha256_file(targets/"manifest.json"),
                    control_manifest_sha256=sha256_file(controls/"manifest.json"),
                    full_registered_matrix=not target.get("diagnostic_subset",False) and target["policies"]==policy_specs(),
                    bootstrap=dict(block_days=20,resamples=2000,seed=20261022,family_size=13),summary=rows,
                    outputs={name:sha256_file(output/name) for name in ("paired-events.parquet","summary.csv","annual.csv","periods.csv","matching-profile.csv")})
    _write_json(output/"manifest.json",manifest)
    return manifest


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--targets",type=Path,required=True)
    parser.add_argument("--controls",type=Path,required=True)
    parser.add_argument("--output",type=Path,required=True)
    args = parser.parse_args()
    result = write_report(args.targets,args.controls,args.output)
    print(json.dumps({"status":result["status"],"full_matrix":result["full_registered_matrix"],"summary":result["summary"]}),flush=True)


if __name__=="__main__":
    main()
