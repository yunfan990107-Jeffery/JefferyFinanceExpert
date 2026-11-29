"""Read-only full-history trend entry study on the frozen mainboard bundle."""
from copy import copy
from dataclasses import replace
from datetime import date
import json
from pathlib import Path

import duckdb
import numpy as np
import pandas as pd

from core.quant.contracts import STANDARD_BAR_COLUMNS
from core.quant.research.calendar_statistics import calendar_bootstrap, holm_adjust
from core.strategy_three.calendar_study import checked_parts
from core.strategy_two.costs import HistoricalCostSchedule
from core.strategy_two.events import StockReplay
from core.strategy_two.inputs import ROOT, sha256_file, _write_json
from core.strategy_trend.signals import FILTERS, completed_week_ends, industry_confirmation, scan_stock


OUTPUT = ROOT/'research/backtests/2026-11-07-rightside-trend'
BUNDLE = ROOT/'data/strategy_three/2026-10-25-b1-v1'
BACKTESTS = OUTPUT.parent
MAPPING = BACKTESTS/'2026-10-25-strategy-three-b1/entry-quality-v2'
SECTOR = BACKTESTS/'2026-10-18-d53-sector-prelaunch/features.parquet'
START, END = '2017-01-01', '2026-06-30'
BRANCHES = tuple((h,bp) for h in (20,60) for bp in (10,20))
PERIODS = {'2017–2020': (2017,2020), '2021–2023': (2021,2023), '2024–2026': (2024,2026)}


def input_lock():
    ids = {}
    bundle, paths = checked_parts(BUNDLE, 'parts', ids)
    mapping, mapping_paths = checked_parts(MAPPING, 'context_parts', ids)
    if sum(p['rows'] for p in bundle['parts']) != sum(p['rows'] for p in mapping['context_parts']):
        raise ValueError('membership must cover the full quote universe, not a prior candidate subset')
    for file in ('actions.parquet','master.parquet'):
        ids[str(BUNDLE/file)] = bundle['snapshot_hashes'][file]
    for path in (SECTOR,):
        manifest = path.parent/'manifest.json'
        content = json.loads(manifest.read_text(encoding='utf-8'))
        ids[str(path)] = content['output_hashes'][path.name]
        ids[str(manifest)] = sha256_file(manifest)
    runtime = ('core/strategy_two/events.py','core/strategy_two/costs.py','core/quant/contracts.py',
               'core/quant/engine/broker.py','core/quant/engine/constraints.py','core/quant/engine/costs.py',
               'core/quant/engine/corporate_actions.py','core/quant/engine/portfolio.py',
               'core/quant/research/calendar_statistics.py','config/quant/defaults.json')
    for name in runtime:
        path = ROOT/name
        ids[str(path)] = bundle['dependencies']['current_hashes'].get(name) or sha256_file(path)
    for path in (Path(__file__).resolve(), Path(__file__).resolve().with_name('signals.py'), OUTPUT/'PROTOCOL.md'):
        ids[str(path)] = sha256_file(path)
    verify_ids(ids)
    calendar = [date.fromisoformat(day) for day in bundle['calendar']]
    if len([d for d in calendar if d.isoformat() > END]) < 61:
        raise ValueError('60-day horizon does not fit registered window')
    return ids, paths, mapping_paths, calendar


def verify_ids(ids):
    for path, digest in ids.items():
        if sha256_file(path) != digest:
            raise ValueError(f'input drift: {path}')


def attach_industry(opportunities, mapping_paths):
    with duckdb.connect() as con:
        con.register('events', opportunities)
        con.read_parquet(mapping_paths).create_view('mapping')
        con.read_parquet(str(SECTOR)).create_view('sector')
        cols = ['ready120','quoted_members','breadth20','breadth_change5','return20','return60']
        data = con.execute(f'''SELECT e.*, m.industry AS index_code, {','.join('s.'+c for c in cols)}
            FROM events e LEFT JOIN mapping m ON m.ts_code=e.ts_code AND m.trade_date=e.signal_date::DATE
            LEFT JOIN sector s ON s.index_code=m.industry AND s.trade_date=e.signal_date::DATE
            ORDER BY e.ts_code,e.signal_date''').df()
    if len(data) != len(opportunities) or data.duplicated(['ts_code','signal_date']).any():
        raise ValueError('industry join not one to one')
    data['industry'] = industry_confirmation(data)
    if data.industry.notna().mean() < .90:
        raise ValueError('industry feature coverage below 90%; refuse to interpret the branch')
    return data.drop(columns=cols)


def replay_stock(stock, signals, calendar, actions, delist):
    base = StockReplay(stock, calendar, actions, delist_date=delist)
    quotes = {i: float(bar['continuous_close']) for i,bar in base.bars.items()
              if bar['is_tradable'] and not bar['is_suspended'] and np.isfinite(bar['continuous_close'])}
    days = [(base.day_index[p.signal_date.date()], p) for p in signals.itertuples(index=False)]
    for horizon,bp in BRANCHES:
        engine = copy(base)
        engine.schedule = HistoricalCostSchedule(replace(base.schedule.base, slippage_rate=bp/10000))
        engine._cache = {}
        busy = -1
        for i,p in days:
            row = dict(horizon=horizon, bp=bp, ts_code=p.ts_code, signal_date=p.signal_date)
            if i < busy:
                yield dict(row, status='held_skip')
                continue
            event = engine.event(calendar[i], horizon=horizon)
            entered = event['entry_date'] is not None
            if entered:
                if event['entry_date'] != calendar[i+1] or event['exit_signal_date'] != calendar[i+horizon]:
                    raise ValueError('entry/horizon date invariant violated')
                busy = event['exit_index'] if event['exit_index'] is not None else len(calendar)
                if event['exit_index'] is not None and event['exit_index'] <= i+horizon:
                    raise ValueError('exit filled no later than its signal date')
            day5 = quotes.get(i+5) if entered else None
            yield dict(row, status=event['status'], entry_date=event['entry_date'], exit_date=event['exit_date'],
                       reject_reason=event['reject_reason'], net_return=event['return_10'],
                       allocation_return=event['allocation_return_10'], debit=event['buy_debit_10'],
                       mark_return=event['mark_return_10'], below_pivot_day5=day5<p.pivot if day5 is not None else None,
                       unmodeled_action=event['unmodeled_action'])


def compute(paths, mapping_paths, calendar):
    actions = dict(tuple(pd.read_parquet(BUNDLE/'actions.parquet').groupby('ts_code',sort=False)))
    master = pd.read_parquet(BUNDLE/'master.parquet', columns=['ts_code','delist_date'])
    delists = {r.ts_code: pd.Timestamp(r.delist_date).date() for r in master.itertuples() if pd.notna(r.delist_date)}
    week_ends = completed_week_ends(calendar)
    event_parts, signal_parts = [], []
    for i,path in enumerate(paths,1):
        bars = pd.read_parquet(path, columns=list(STANDARD_BAR_COLUMNS))
        bars.trade_date = pd.to_datetime(bars.trade_date).astype('datetime64[ns]')
        events, signals = [], []
        for code,stock in bars.groupby('ts_code',sort=False):
            eligible = scan_stock(stock, calendar, week_ends=week_ends)
            eligible = eligible.loc[eligible.signal_date.between(START,END)].sort_values('signal_date')
            if eligible.empty:
                continue
            signals.append(eligible)
            events.extend(replay_stock(stock, eligible, calendar, actions.get(code), delists.get(code)))
        if events:
            signal_parts.append(pd.concat(signals,ignore_index=True))
            event_parts.append(pd.DataFrame(events))
        if i % 5 == 0 or i == len(paths):
            print(f'Trend: {i}/{len(paths)} parts; {sum(len(x) for x in signal_parts):,} distinct signals',flush=True)
    return attach_industry(pd.concat(signal_parts,ignore_index=True),mapping_paths), pd.concat(event_parts,ignore_index=True)


def metrics(frame):
    closed = frame[frame.status.eq('closed')]
    resolved = frame[frame.status.isin(['closed','rejected'])]
    opened = frame[frame.status.isin(['open','open_delisted'])]
    returns = closed.net_return
    stress_denom = len(resolved)+len(opened)
    return dict(raw=len(frame), held_skip=int(frame.status.eq('held_skip').sum()), closed=len(closed),
                rejected=int(frame.status.eq('rejected').sum()), open=len(opened),
                win=(returns>0).mean(), mean=returns.mean(), median=returns.median(), p05=returns.quantile(.05),
                mean_attempt=resolved.allocation_return.mean(),
                all_open_loss_mean=(resolved.allocation_return.sum()-opened.debit.sum()/100000)/stress_denom
                if stress_denom else np.nan,
                below_pivot_day5=frame.below_pivot_day5.dropna().mean(),
                day5_known=int(frame.below_pivot_day5.notna().sum()),
                distinct_signal_dates=frame.signal_date.nunique())


def contrast(resolved, name):
    known = resolved.loc[resolved[name].notna()]
    strata = known.groupby(['signal_date',name],observed=True).allocation_return.mean().unstack()
    if not {True,False}.issubset(strata.columns):
        return pd.Series(index=pd.DatetimeIndex([], name='signal_date'),dtype=float)
    return (strata[True]-strata[False]).dropna()


def summarize(events, opportunities, calendar):
    key = ['ts_code','signal_date']
    if len(events) != len(opportunities)*len(BRANCHES) or events.duplicated(key+['horizon','bp']).any():
        raise ValueError('opportunity/replay population mismatch')
    events = events.merge(opportunities,on=key,validate='many_to_one')
    summaries, periods, annual, comparisons = [], [], [], []
    comparison_days = pd.DatetimeIndex(calendar)
    comparison_days = comparison_days[(comparison_days>=START)&(comparison_days<=END)]
    for (h,bp), frame in events.groupby(['horizon','bp']):
        resolved = frame.loc[frame.status.isin(['closed','rejected'])]
        for name in ('break60', *FILTERS):
            sub = frame if name=='break60' else frame.loc[frame[name].eq(True).fillna(False)]
            stats = metrics(sub)
            summaries.append(dict(horizon=h,bp=bp,rule=name,
                                  unknown=int(frame[name].isna().sum()) if name!='break60' else 0,**stats))
            for year, year_frame in sub.groupby(sub.signal_date.dt.year):
                annual.append(dict(horizon=h,bp=bp,rule=name,year=year,**metrics(year_frame)))
            delta = contrast(resolved,name) if name!='break60' else None
            if delta is not None:
                info = calendar_bootstrap(delta,comparison_days,samples=5000,seed=20261107,block_length=60)
                comparisons.append(dict(horizon=h,bp=bp,rule=name,**info))
            for tag,(lo,hi) in PERIODS.items():
                data = sub.loc[sub.signal_date.dt.year.between(lo,hi)]
                increments = delta.loc[pd.Index(delta.index.year).isin(range(lo,hi+1))] if delta is not None else None
                periods.append(dict(horizon=h,bp=bp,rule=name,period=tag,
                    contrast=increments.mean() if increments is not None else np.nan, **metrics(data)))
    tables = {name:pd.DataFrame(value) for name,value in [('summary',summaries),('periods',periods),
              ('annual',annual),('comparisons',comparisons)]}
    comp = tables['comparisons']
    main = comp.horizon.eq(20)&comp.bp.eq(20)
    comp['holm_primary'] = np.nan
    comp.loc[main,'holm_primary'] = holm_adjust(comp.loc[main,'p_centered'].fillna(1).tolist())
    return events, tables


def main():
    if (OUTPUT/'input-freeze.json').exists():
        raise FileExistsError('preserve existing research run')
    ids,paths,mapping_paths,calendar = input_lock()
    _write_json(OUTPUT/'input-freeze.json',dict(inputs={str(Path(p).relative_to(ROOT)):h for p,h in ids.items()},
        branches=BRANCHES, stage='before_outcomes', start=START,end=END, independent_universe=True))
    print(f'Frozen {len(paths)} quote parts; running independently priced 10/20bp branches.',flush=True)
    opportunities, events = compute(paths,mapping_paths,calendar)
    events, tables = summarize(events,opportunities,calendar)
    opportunities.to_parquet(OUTPUT/'signals.parquet',index=False)
    events.to_parquet(OUTPUT/'events.parquet',index=False)
    for name,table in tables.items():
        table.to_csv(OUTPUT/f'{name}.csv',index=False)
    verify_ids(ids)
    _write_json(OUTPUT/'complete.json',dict(status='complete', signals=len(opportunities),events=len(events),
        hashes={p.name:sha256_file(p) for p in OUTPUT.iterdir() if p.is_file() and p.suffix in ('.csv','.parquet','.json')}))
    print(f'Trend completed: {len(opportunities):,} signals, {len(events):,} branch dispositions.',flush=True)


if __name__ == '__main__':
    main()
