"""Separate D52 sector continuation descriptions from D23 event outcomes."""
from pathlib import Path
import numpy as np
import pandas as pd
from core.quant.research import strategy_one_d33_rank as r
from core.quant.research.calendar_statistics import calendar_bootstrap,holm_adjust
from core.quant.research.sector_cycle import POLICIES
from core.quant.research.strategy_one_d52 import OUTPUT,PERIODS


def forward_labels(daily,horizons=(20,60)):
    data=daily.copy();data.trade_date=pd.to_datetime(data.trade_date)
    if data.duplicated(['index_code','trade_date']).any():
        raise ValueError('duplicate forward-sector dates')
    dates=pd.DatetimeIndex(sorted(data.trade_date.unique()),name='trade_date')
    parts=[]
    for code,g in data.groupby('index_code',sort=True):
        g=g.set_index('trade_date').reindex(dates)
        out=pd.DataFrame({'trade_date':dates,'index_code':code})
        for h in horizons:
            returns={}
            for key in ('daily_return','market_return'):
                returns[key]=(1+g[key]).rolling(h).apply(np.prod,raw=True).shift(-(h+1))-1
            out[f'forward{h}']=(returns['daily_return']-returns['market_return']).to_numpy()
            out[f'target{h}']=pd.Series(dates).shift(-(h+1)).to_numpy()
        parts.append(out)
    return pd.concat(parts,ignore_index=True)


def state_groups(frame,policy):
    if policy in ('sector_price_rank','sector_flow_rank'):
        column='sector_price_score' if policy=='sector_price_rank' else 'sector_flow_score'
        pct=frame.groupby('trade_date')[column].rank(pct=True)
        return pct.ge(.8),pct.le(.2)
    eligible=frame.w_ready.eq(True)
    if policy=='dual_trend':
        eligible=eligible & frame.m_ready.eq(True)
    elif policy=='weekly_flow':
        eligible=eligible & frame.w_flow4.notna() & frame.w_large_flow4.notna()
    elif policy=='weekly_volume':
        eligible=eligible & frame.w_volume_ratio.notna() & frame.w_amount_ratio.notna()
    return eligible & frame[policy].eq(True),eligible & frame[policy].eq(False)


def board_contrasts(features,labels):
    panel=features.merge(labels,on=['index_code','trade_date'],how='left',validate='one_to_one')
    calendar=pd.DatetimeIndex(sorted(panel.trade_date.unique()),name='trade_date')
    rows=[];traces=[]
    for policy in POLICIES:
        high,low=state_groups(panel,policy)
        for horizon in (20,60):
            key=f'forward{horizon}'
            high_values=panel.loc[high & panel[key].notna()].groupby('trade_date')[key]
            low_values=panel.loc[low & panel[key].notna()].groupby('trade_date')[key]
            means=pd.DataFrame(dict(high=high_values.mean(),low=low_values.mean(),
                high_n=high_values.size(),low_n=low_values.size())).reindex(calendar)
            means['difference']=(means.high-means.low).where(means.high_n.ge(3)&means.low_n.ge(3))
            for period,lo,hi in PERIODS:
                dates=calendar[(calendar.year>=lo)&(calendar.year<=hi)];part=means.loc[dates]
                valid=part.difference.notna()
                rows.append(dict(policy=policy,horizon=horizon,period=period,
                    high_excess=part.loc[valid,'high'].mean(),low_excess=part.loc[valid,'low'].mean(),
                    mean_high_members=part.loc[valid,'high_n'].mean(),mean_low_members=part.loc[valid,'low_n'].mean(),
                    **calendar_bootstrap(part.difference,dates,block_length=60,samples=1000,seed=7)))
            traces.append(means.reset_index().assign(policy=policy,horizon=horizon))
    return pd.DataFrame(rows),pd.concat(traces,ignore_index=True)


def run():
    if (OUTPUT/'manifest.json').exists():
        from core.quant.research.execution_budget_review import verify_archive
        print('[D52 board] immutable archive',verify_archive(OUTPUT));return
    if (OUTPUT/'board_registry.json').exists():
        raise ValueError('preserve incomplete board study before restarting')
    sources={str(OUTPUT/n):r._sha256(OUTPUT/n) for n in ('BOARD_SPEC.md','daily_inputs.parquet','sector_features.parquet','intervals.csv')}
    r._write_json(OUTPUT/'board_registry.json',dict(sources=sources,code={str(Path(__file__)):r._sha256(Path(__file__))},
        family='36 board plus 36 conditional stock tests, unified Holm72',formal='unchanged D23/v3'))
    labels=forward_labels(pd.read_parquet(OUTPUT/'daily_inputs.parquet'))
    labels.to_parquet(OUTPUT/'board_forward_labels.parquet',index=False)
    table,traces=board_contrasts(pd.read_parquet(OUTPUT/'sector_features.parquet'),labels)
    table.to_csv(OUTPUT/'board_intervals.csv',index=False);traces.to_parquet(OUTPUT/'board_daily_contrasts.parquet',index=False)
    stock=pd.read_csv(OUTPUT/'intervals.csv',float_precision='round_trip').assign(study='conditional_stock')
    combined=pd.concat([stock,table.assign(study='sector_forward',metric='mean')],ignore_index=True)
    combined['holm72']=holm_adjust(combined.p_centered)
    combined.to_csv(OUTPUT/'combined_intervals.csv',index=False)
    print('[D52 board] completed',len(table),'comparisons; unified family',len(combined),flush=True)


if __name__=='__main__':
    run()
