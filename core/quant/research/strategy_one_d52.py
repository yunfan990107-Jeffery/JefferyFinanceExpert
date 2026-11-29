"""D52 sector-cycle data audit and preregistered conditional event screen."""
from pathlib import Path
import json
import numpy as np
import pandas as pd
from core.quant.config import QuantSettings
from core.quant.data.repository import QuantRepository
from core.quant.research import strategy_one_d33_rank as r
from core.quant.research.calendar_statistics import calendar_bootstrap,holm_adjust
from core.quant.research.sector_cycle import POLICIES,build_cycle_panel,select_candidates

OUTPUT=Path('research/backtests/2026-10-18-d52-sector-cycle')
SOURCE=Path('research/backtests/2026-10-10-d33-executable-labels/labels.parquet')
PERIODS=(('2016-2020',2016,2020),('2021-2024',2021,2024),('2025-2026',2025,2026))


def selection_statistics(selected):
    rows=[]
    for name,lo,hi in PERIODS:
        part=selected.loc[selected.trade_date.dt.year.between(lo,hi)]
        closed=part.loc[part.label_status.eq('closed') & part.label_net_return.notna()]
        values=closed.label_net_return
        rows.append(dict(period=name,selected=len(part),closed=len(closed),
            closed_fraction=len(closed)/len(part) if len(part) else np.nan,
            win_rate=values.gt(0).mean() if len(values) else np.nan,mean_return=values.mean(),
            median_return=values.median(),q05=values.quantile(.05),q95=values.quantile(.95),
            signal_dates=part.trade_date.nunique(),evaluated_dates=closed.trade_date.nunique(),
            selected_industries=part.index_code.nunique()))
    return pd.DataFrame(rows)


def authorized_candidates(table):
    baseline=table.loc[table.policy.eq('baseline')].set_index('period')
    allowed=[]
    for policy,group in table.loc[table.policy.ne('baseline')].groupby('policy'):
        if set(group.period)!=set(baseline.index):
            continue
        increments=[];passed=True
        for row in group.itertuples():
            base=baseline.loc[row.period]
            passed=passed and row.closed>=50 and row.closed_fraction>=.4 and row.win_rate>=base.win_rate and row.mean_return>=base.mean_return
            increments.append(row.mean_return-base.mean_return)
        if passed:
            allowed.append((min(increments),policy))
    return [policy for _,policy in sorted(allowed,key=lambda x:(-x[0],x[1]))[:2]]


def load_inputs(repo):
    c=repo.connection
    overlap=c.execute("""SELECT count(*) FROM raw_industry_member a JOIN raw_industry_member b
        ON a.ts_code=b.ts_code AND a.index_code<b.index_code
        AND a.in_date<coalesce(b.out_date,DATE '2099-01-01')
        AND b.in_date<coalesce(a.out_date,DATE '2099-01-01')""").fetchone()[0]
    if overlap:
        raise ValueError('overlapping historical industry intervals')
    fields={'daily_return':'industry_daily_return_equal_weight','amount_share':'industry_amount_share'}
    expressions=', '.join(f"try_cast(json_extract_string(s.payload_json,'$.{v}') AS DOUBLE) AS {k}" for k,v in fields.items())
    industry=c.execute(f"""SELECT s.index_code,s.trade_date,{expressions},
        try_cast(json_extract_string(m.payload_json,'$.market_daily_return_ew') AS DOUBLE) AS market_return
        FROM industry_state_daily s LEFT JOIN market_state_daily m ON s.trade_date=m.trade_date
        AND m.feature_version='market.v1' AND m.universe_id='mainboard'
        WHERE s.feature_version='industry.sw_l1.v1' AND s.universe_id='mainboard'
        AND s.trade_date<=DATE '2026-08-27' ORDER BY s.index_code,s.trade_date""").df()
    print('[D52] aggregating historical-member moneyflow',flush=True)
    flows=c.execute("""WITH members AS (
        SELECT i.index_code,d.ts_code,d.trade_date,d.amount*1000 AS amount,d.vol*100 AS volume,
            f.net_mf_amount*10000 AS net_flow,
            (f.buy_lg_amount+f.buy_elg_amount-f.sell_lg_amount-f.sell_elg_amount)*10000 AS large_flow
        FROM raw_daily d JOIN raw_industry_member i ON d.ts_code=i.ts_code AND d.trade_date>=i.in_date
            AND (i.out_date IS NULL OR d.trade_date<i.out_date)
        LEFT JOIN raw_moneyflow f ON f.ts_code=d.ts_code AND f.trade_date=d.trade_date
        WHERE d.trade_date BETWEEN DATE '2016-01-04' AND DATE '2026-08-27'
            AND substr(d.ts_code,1,3) IN ('000','001','002','003','600','601','603','605')
            AND d.amount>0 AND d.vol>0)
        SELECT index_code,trade_date,sum(amount) AS amount,sum(volume) AS volume,
            sum(CASE WHEN net_flow IS NOT NULL AND large_flow IS NOT NULL THEN net_flow END) AS net_flow,
            sum(CASE WHEN net_flow IS NOT NULL AND large_flow IS NOT NULL THEN large_flow END) AS large_flow,
            sum(CASE WHEN net_flow IS NOT NULL AND large_flow IS NOT NULL THEN amount ELSE 0 END) AS matched_amount,
            sum(CASE WHEN net_flow IS NOT NULL AND large_flow IS NOT NULL THEN amount ELSE 0 END)/sum(amount) AS flow_coverage,
            avg(CASE WHEN net_flow IS NOT NULL AND large_flow IS NOT NULL THEN 1.0 ELSE 0 END) AS flow_count_coverage,
            count(*) AS quoted_members
        FROM members GROUP BY index_code,trade_date""").df()
    daily=industry.merge(flows,on=['index_code','trade_date'],how='left',validate='one_to_one')
    coverage=flows.groupby(flows.trade_date.dt.year).agg(sector_dates=('index_code','size'),
        mean_amount_coverage=('flow_coverage','mean'),mean_count_coverage=('flow_count_coverage','mean'))
    data_audit=dict(database_version=repo.data_version(),industry_rows=len(industry),flow_rows=len(flows),
        overlapping_intervals=overlap,missing_return=int(industry.daily_return.isna().sum()),
        missing_market_return=int(industry.market_return.isna().sum()),
        moneyflow=c.execute('SELECT count(*),min(trade_date),max(trade_date) FROM raw_moneyflow').fetchone(),
        financial_rows=c.execute('SELECT count(*) FROM raw_fina_indicator').fetchone()[0],
        definitions={'industry':'synthetic historical-member mainboard equal-weight; not official sw_daily',
            'flow':'active order net flow; not institutional holdings','turnover_proxy':'not net inflow'},
        yearly_flow_coverage=coverage.reset_index().rename(columns={'trade_date':'year'}).to_dict('records'))
    keys=pd.read_parquet(SOURCE)[['ts_code','trade_date']]
    keys.trade_date=pd.to_datetime(keys.trade_date).dt.date;c.register('d52_keys',keys)
    mapping=c.execute("""SELECT k.ts_code,k.trade_date,i.index_code FROM d52_keys k
        LEFT JOIN raw_industry_member i ON k.ts_code=i.ts_code AND k.trade_date>=i.in_date
        AND (i.out_date IS NULL OR k.trade_date<i.out_date)""").df()
    c.unregister('d52_keys')
    if len(mapping)!=len(keys) or mapping.duplicated(['ts_code','trade_date']).any():
        raise ValueError('candidate historical mapping')
    return daily,mapping,data_audit


def run():
    if (OUTPUT/'manifest.json').exists():
        from core.quant.research.execution_budget_review import verify_archive
        print('[D52] immutable archive',verify_archive(OUTPUT));return
    if (OUTPUT/'registry.json').exists():
        raise ValueError('preserve incomplete D52 run before restarting')
    labels=pd.read_parquet(SOURCE);labels.trade_date=pd.to_datetime(labels.trade_date)
    if labels.duplicated(['ts_code','trade_date']).any() or labels.loc[labels.label_status.eq('closed'),'episode_id'].duplicated().any():
        raise ValueError('candidate / closed episode duplication')
    repo=QuantRepository(QuantSettings.from_env().db_path,read_only=True)
    try:
        version=repo.data_version();daily,mapping,audit=load_inputs(repo)
        if version!=repo.data_version():
            raise ValueError('database changed during read')
    finally:
        repo.close()
    registry=dict(spec_sha256=r._sha256(OUTPUT/'SPEC.md'),source_sha256=r._sha256(SOURCE),
        code={str(p):r._sha256(p) for p in (Path(__file__),Path(__file__).with_name('sector_cycle.py'))},
        database_version=version,policies=['baseline',*POLICIES],formal='unchanged D23/v3')
    r._write_json(OUTPUT/'registry.json',registry);r._write_json(OUTPUT/'data_audit.json',audit)
    daily.to_parquet(OUTPUT/'daily_inputs.parquet',index=False);mapping.to_parquet(OUTPUT/'historical_mapping.parquet',index=False)
    features=build_cycle_panel(daily);features.to_parquet(OUTPUT/'sector_features.parquet',index=False)
    mapping.trade_date=pd.to_datetime(mapping.trade_date)
    panel=labels.merge(mapping,on=['ts_code','trade_date'],how='left',validate='one_to_one').merge(
        features,on=['index_code','trade_date'],how='left',validate='many_to_one')
    panel.to_parquet(OUTPUT/'candidate_panel.parquet',index=False)
    rows=[];selected={};coverage=[]
    for policy in ['baseline',*POLICIES]:
        part=select_candidates(panel,policy);selected[policy]=part
        part[['ts_code','trade_date','screen_score','index_code','episode_id','label_status','label_net_return']].to_csv(
            OUTPUT/(policy+'_selection.csv'),index=False)
        rows.extend(dict(policy=policy,**row) for row in selection_statistics(part).to_dict('records'))
        print('[D52 screen]',policy,'selected',len(part),flush=True)
    table=pd.DataFrame(rows);table.to_csv(OUTPUT/'screen.csv',index=False)
    for year,part in panel.groupby(panel.trade_date.dt.year):
        coverage.append(dict(year=int(year),candidates=len(part),industry_coverage=float(part.index_code.notna().mean()),
            weekly_ready=float(part.w_ready.eq(True).mean()),monthly_ready=float(part.m_ready.eq(True).mean()),
            flow4_available=float(part.w_flow4.notna().mean())))
    pd.DataFrame(coverage).to_csv(OUTPUT/'coverage.csv',index=False)
    calendar=pd.DatetimeIndex(sorted(daily.trade_date.unique()));intervals=[]
    for policy in POLICIES:
        for metric in ('mean','win'):
            means={}
            for name in ('baseline',policy):
                closed=selected[name].loc[selected[name].label_status.eq('closed') & selected[name].label_net_return.notna()].copy()
                closed['value']=closed.label_net_return if metric=='mean' else closed.label_net_return.gt(0).astype(float)
                means[name]=closed.groupby('trade_date').value.mean()
            delta=means[policy]-means['baseline']
            for period,lo,hi in PERIODS:
                dates=calendar[(calendar.year>=lo)&(calendar.year<=hi)]
                intervals.append(dict(policy=policy,metric=metric,period=period,
                    **calendar_bootstrap(delta.reindex(dates),dates,block_length=60,samples=1000,seed=7)))
    for row,p in zip(intervals,holm_adjust([x['p_centered'] for x in intervals])):
        row['holm_p']=p
    pd.DataFrame(intervals).to_csv(OUTPUT/'intervals.csv',index=False)
    allowed=authorized_candidates(table)
    r._write_json(OUTPUT/'account_authorization.json',dict(candidates=allowed,
        status='research_accounts_authorized' if allowed else 'no_candidate_passed',production_upgrade=False,
        note='conditional labels, not executable portfolio returns; not fresh OOS'))
    print('[D52] screen complete; account candidates',allowed,flush=True)


if __name__=='__main__':
    run()
