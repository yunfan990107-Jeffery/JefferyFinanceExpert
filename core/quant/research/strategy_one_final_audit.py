"""D56 current-data coverage and whole-account independent ledger checks."""
from __future__ import annotations

from dataclasses import replace
from datetime import date
from pathlib import Path

import pandas as pd

from core.quant.config import QuantSettings
from core.quant.data.repository import QuantRepository
from core.quant.engine.constraints import check_tradability
from core.quant.engine.costs import CostModel
from core.quant.contracts import OrderSide
from core.quant.research.financial_point_in_time import FINANCIAL_SNAPSHOT_SQL
from core.quant.research.scaling_catalog_review import validate_ledger
from core.quant.research.strategy_one_final_validation import OUTPUT,REFERENCES,NEW_ACCOUNTS,account_path,read_csv
from core.quant.research import strategy_one_d33_rank as r

LIMITATIONS = {
    'historical_master': dict(status='unresolved',impact='原始行情中有两只主板前缀证券缺master/财务/行业历史，股票池覆盖未证完整。'),
    'financial_vintages': dict(status='unresolved',impact='公告日期关联不证明数值为当时原始版本；无完整修订版本档案。'),
    'historical_st': dict(status='unresolved',impact='namechange近似ST，不是官方逐日风险警示状态；无法证明完整排除。'),
    'opening_capacity': dict(status='unresolved',impact='开盘撮合使用全天量能容量及日线质量标志，非开盘集合竞价盘口。'),
    'tax_schedule': dict(status='unresolved',impact='固定印花税/过户费没有逐日期重建历史费率；现金分红税亦有近似。'),
    'selection_bias': dict(status='unresolved',impact='全部历史反复用于选择；本轮区间不能修正历次全部试验选择偏差。'),
    'benchmark_dividends': dict(status='unresolved',impact='只有沪深300价格指数，缺全收益及可交易ETF费率/跟踪误差，不能精确宣称alpha。'),
    'forward_data': dict(status='unresolved',impact='本次直接查库截至2026-09-29；未积累本轮冻结后的真实前瞻交易。'),
}


def data_audit(repo, entries):
    connection=repo.connection
    facts={}
    for name,col in [('raw_daily','trade_date'),('trade_calendar','cal_date'),('raw_fina_indicator','ann_date'),
                     ('raw_adj_factor','trade_date'),('raw_stk_limit','trade_date'),('raw_index_daily','trade_date')]:
        count,first,last=connection.execute(f'SELECT count(*),min({col}),max({col}) FROM {name}').fetchone()
        facts[name]=dict(rows=count,first=str(first),last=str(last))
    facts['master_states']=connection.execute('SELECT list_status,count(*) AS stocks FROM security_master GROUP BY 1').df().to_dict('records')
    facts['daily_without_master']=connection.execute('SELECT count(*) FROM raw_daily d LEFT JOIN security_master s USING(ts_code) WHERE s.ts_code IS NULL').fetchone()[0]
    facts['daily_without_master_details']=connection.execute("SELECT d.ts_code,count(*) AS rows,min(d.trade_date) AS first_date,max(d.trade_date) AS last_date, "
        "sum(CASE WHEN d.trade_date>='2016-01-04' THEN 1 ELSE 0 END) AS research_rows "
        "FROM raw_daily d LEFT JOIN security_master s USING(ts_code) WHERE s.ts_code IS NULL GROUP BY 1 ORDER BY 1").df().to_dict('records')
    facts['delisted_with_bars']=connection.execute("SELECT count(DISTINCT s.ts_code) FROM security_master s JOIN raw_daily d USING(ts_code) WHERE s.list_status='D'").fetchone()[0]
    facts['dividend_status']=connection.execute('SELECT div_proc,count(*) AS rows,count(record_date) AS dated FROM raw_dividend GROUP BY 1').df().to_dict('records')
    facts['same_announcement_multi_periods']=connection.execute('SELECT count(*) FROM (SELECT ts_code,ann_date FROM raw_fina_indicator GROUP BY 1,2 HAVING count(*)>1)').fetchone()[0]
    connection.register('_d56_entries',entries[['ts_code','signal_date']].drop_duplicates())
    try:
        joined=connection.execute(f"""
            SELECT e.ts_code,e.signal_date,f.ann_date,f.end_date,f.q_ocf_to_sales,
                   date_diff('day',f.ann_date,CAST(e.signal_date AS DATE)) AS financial_age_days,
                   v.pb
            FROM _d56_entries e
            ASOF LEFT JOIN {FINANCIAL_SNAPSHOT_SQL} f
              ON e.ts_code=f.ts_code AND CAST(e.signal_date AS DATE)>f.ann_date
            LEFT JOIN raw_daily_valuation v ON e.ts_code=v.ts_code AND CAST(e.signal_date AS DATE)=v.trade_date
            ORDER BY e.signal_date,e.ts_code
        """).df()
    finally:
        connection.unregister('_d56_entries')
    valid=(joined.ann_date.notna() & joined.financial_age_days.between(1,550)
           & joined.q_ocf_to_sales.gt(0) & joined.pb.gt(0))
    facts['entry_financial_time_checks']=dict(unique_entry_signals=len(joined),failed=int((~valid).sum()),
        note='latest strictly prior announcement and positive cash/PB only; percentile identity remains covered by frozen archive')
    joined.to_csv(OUTPUT/'entry_financial_audit.csv',index=False)
    return dict(status='audited_with_explicit_limitations',database_version=repo.data_version(),facts=facts,
                limitations=LIMITATIONS,raw_input_truth_independently_verified=False)


def audit_paths(directory=None):
    if directory is None:
        return {name:account_path(name) for name in [*REFERENCES,*NEW_ACCOUNTS]}
    directory=Path(directory)
    return {name:directory/name for name in [*REFERENCES,*NEW_ACCOUNTS]}


def run(directory=None):
    global OUTPUT
    if directory is not None:
        OUTPUT=Path(directory)
    paths=audit_paths(directory)
    frames={name:{kind:read_csv(path/(kind+'.csv')) for kind in
        ('orders','fills','equity','trades','corporate_actions')} for name,path in paths.items()}
    entries=pd.concat([f['orders'].loc[f['orders'].reason.eq('entry'),['ts_code','signal_date']] for f in frames.values()]).drop_duplicates()
    codes=sorted({code for f in frames.values() for code in f['fills'].ts_code})
    repo=QuantRepository(QuantSettings.from_env().db_path,read_only=True)
    try:
        facts=data_audit(repo,entries)
        quotes=repo.load_standard_bars(date(2016,1,4),date(2026,8,27),codes)
    finally:
        repo.close()
    quotes.to_parquet(OUTPUT/'ledger_quotes.parquet',index=False)
    indexed=quotes.assign(trade_date=quotes.trade_date.map(str)).set_index(['ts_code','trade_date'])
    checks={}
    for name,frame in frames.items():
        costs=replace(CostModel.load_defaults(),slippage_rate=int(name.rsplit('slip',1)[1])/10000)
        result=validate_ledger(frame['fills'],frame['corporate_actions'],pd.DataFrame(),frame['equity'],quotes,costs,frame['trades'])
        order_dates=frame['orders'].set_index('order_id').signal_date
        for fill in frame['fills'].itertuples():
            if fill.trade_date<=order_dates.loc[r.original_order_id(fill.order_id)]:
                raise ValueError('non-causal signal-fill time')
            bar=indexed.loc[(fill.ts_code,str(fill.trade_date))]
            if check_tradability(OrderSide(fill.side),bar,persistent=fill.side=='sell',quantity=int(fill.quantity),
                                 lot_size=costs.lot_size,position_shares=int(fill.quantity) if fill.side=='sell' else None):
                raise ValueError('filled order violates current tradability checks')
            if fill.quantity>int(float(bar.volume_shares)*costs.max_volume_participation//costs.lot_size)*costs.lot_size:
                raise ValueError('fill exceeds daily volume cap')
        result.update(next_open=True,tradability=True,volume_cap=True,
                      quote_stale_valuation_possible=True,independent_market_truth_not_proven=True)
        checks[name]=result
        print('[D56 audit] full ledger',name,result['fills'],result['equity_dates'],flush=True)
        r._write_json(OUTPUT/'ledger_review.json',dict(status='running',accounts=checks))
    r._write_json(OUTPUT/'data_audit.json',facts)
    r._write_json(OUTPUT/'ledger_review.json',dict(status='passed_with_data_model_limits',accounts=checks,
        quote_sha256=r._sha256(OUTPUT/'ledger_quotes.parquet')))


if __name__=='__main__':
    import argparse
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--directory',type=Path)
    run(parser.parse_args().directory)
