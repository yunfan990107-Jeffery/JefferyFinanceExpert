"""Replay two retest entries against the exact previous naked-breakout tape."""
from copy import copy
from dataclasses import replace
from datetime import date
from pathlib import Path

import numpy as np
import pandas as pd

from core.quant.contracts import STANDARD_BAR_COLUMNS
from core.quant.research.calendar_statistics import calendar_bootstrap, holm_adjust
from core.strategy_trend import study as source
from core.strategy_trend.retest import MODES, TOUCH_DAYS, CONFIRM_DAYS, Quote, replay_anchors
from core.strategy_two.costs import HistoricalCostSchedule
from core.strategy_two.events import StockReplay
from core.strategy_two.inputs import ROOT, sha256_file, _write_json


OUTPUT = ROOT/'research/backtests/2026-11-08-breakout-retest'
KEY = ['ts_code','signal_date','horizon','bp']


def read_json(path):
    import json
    return json.loads(path.read_text(encoding='utf-8'))


def lock_inputs():
    frozen = read_json(source.OUTPUT/'input-freeze.json')
    finished = read_json(source.OUTPUT/'complete.json')
    if finished['status'] != 'complete' or finished['events'] != 4*finished['signals']:
        raise ValueError('complete baseline required')
    ids = {str(ROOT/file):digest for file,digest in frozen['inputs'].items()}
    ids.update({str(source.OUTPUT/file):digest for file,digest in finished['hashes'].items()})
    for path in (Path(__file__).resolve(),Path(__file__).resolve().with_name('retest.py'),
                 OUTPUT/'PROTOCOL.md',source.OUTPUT/'complete.json'):
        ids[str(path)] = sha256_file(path)
    source.verify_ids(ids)
    manifest = read_json(source.BUNDLE/'manifest.json')
    calendar = [date.fromisoformat(day) for day in manifest['calendar']]
    cutoff = min(date.fromisoformat(source.END), calendar[-(60+TOUCH_DAYS+CONFIRM_DAYS+2)])
    return ids, [source.BUNDLE/p['path'] for p in manifest['parts']], calendar, cutoff


def baseline(cutoff):
    fields = KEY+['status','pivot','entry_date','exit_date','net_return','allocation_return']
    frame = pd.read_parquet(source.OUTPUT/'events.parquet',columns=fields)
    frame.signal_date = pd.to_datetime(frame.signal_date).dt.date
    frame = frame.loc[(frame.signal_date<=cutoff) & frame.status.ne('held_skip')].copy()
    if frame.duplicated(KEY).any() or not set(frame.status).issubset({'closed','rejected','open','open_delisted'}):
        raise ValueError('invalid baseline cohort')
    return frame.rename(columns={x:'base_'+x for x in fields if x not in KEY+['pivot']})


def valid_quotes(bars):
    result = {}
    for index,bar in bars.items():
        low,close,high = (float(bar['continuous_'+c]) for c in ('low','close','high'))
        if (bar['is_suspended'] or not bar['is_tradable'] or not np.isfinite([low,close,high]).all()
                or not 0<low<=close<=high):
            continue
        result[index] = Quote(low,close,high,bool(bar['is_entry_eligible']),bool(bar['is_st_approx']))
    return result


def run_stock(stock, group, calendar, actions, delist):
    base = StockReplay(stock,calendar,actions,delist_date=delist)
    quotes = valid_quotes(base.bars)
    last = len(calendar)-1
    for (h,bp),raw in group.groupby(['horizon','bp'],sort=False):
        engine = copy(base)
        engine._cache = {}
        engine.schedule = HistoricalCostSchedule(replace(base.schedule.base,slippage_rate=bp/10000))
        anchors = [(base.day_index[r.signal_date],r.pivot) for r in raw.sort_values('signal_date').itertuples()]
        def event_at_close(i):
            return engine.event(calendar[i],horizon=h)
        for mode in MODES:
            for (origin,pivot),row in zip(anchors,replay_anchors(quotes,anchors,last,mode,event_at_close),strict=True):
                event = row.event or {}
                decision = row.outcome.decision if row.outcome else None
                touch = row.outcome.touch if row.outcome else None
                if row.status=='unresolved':
                    raise ValueError('registered opportunity lacked full decision horizon')
                if event.get('entry_date') is not None:
                    if event['entry_date']!=calendar[decision+1] or event['exit_signal_date']!=calendar[decision+h]:
                        raise ValueError('entry or exit confirmed too early')
                resolved_zero = not event or event['status']=='rejected'
                yield dict(ts_code=base.code, signal_date=calendar[origin], horizon=h, bp=bp, mode=mode,
                           status=row.status, touch_date=calendar[touch] if touch is not None else None,
                           decision_date=calendar[decision] if decision is not None else None,
                           ready=bool(event), wait_days=decision-origin if event else None,
                           decision_ratio=quotes[decision].close/pivot if event else None,
                           entry_date=event.get('entry_date'), exit_date=event.get('exit_date'),
                           reject_reason=event.get('reject_reason'), net_return=event.get('return_10',np.nan),
                           allocation_return=0. if resolved_zero else event['allocation_return_10'])


def compute(paths, calendar, origins):
    by_code = dict(tuple(origins.groupby('ts_code',sort=False)))
    actions = dict(tuple(pd.read_parquet(source.BUNDLE/'actions.parquet').groupby('ts_code',sort=False)))
    master = pd.read_parquet(source.BUNDLE/'master.parquet',columns=['ts_code','delist_date'])
    delists = {r.ts_code:pd.Timestamp(r.delist_date).date() for r in master.itertuples() if pd.notna(r.delist_date)}
    outputs = []
    for i,path in enumerate(paths,1):
        bars = pd.read_parquet(path,columns=list(STANDARD_BAR_COLUMNS))
        rows = [r for code,stock in bars.groupby('ts_code',sort=False) if code in by_code
                for r in run_stock(stock,by_code[code],calendar,actions.get(code),delists.get(code))]
        if rows:
            outputs.append(pd.DataFrame(rows))
        if i % 10==0 or i==len(paths):
            print(f'Retest: {i}/{len(paths)} parts; {sum(len(x) for x in outputs):,} comparisons',flush=True)
    tape = pd.concat(outputs,ignore_index=True).merge(origins,on=KEY,validate='many_to_one')
    if len(tape)!=len(origins)*len(MODES) or tape.duplicated(KEY+['mode']).any():
        raise ValueError('not every baseline opportunity received both dispositions')
    tape['delta'] = tape.allocation_return-tape.base_allocation_return
    return tape


def metrics(frame):
    resolved = frame[frame.delta.notna()]
    closed = frame.loc[frame.status.eq('closed'),'net_return']
    base_closed = frame.loc[frame.base_status.eq('closed'),'base_net_return']
    skipped = resolved.loc[resolved.entry_date.isna()]
    both_closed = resolved.loc[resolved.status.eq('closed')&resolved.base_status.eq('closed')]
    return dict(anchors=len(frame), resolved=len(resolved), open_either=len(frame)-len(resolved),
                ready=int(frame.ready.sum()), rejected=int(frame.status.eq('rejected').sum()),
                entered=int(frame.entry_date.notna().sum()), closed=len(closed), base_closed=len(base_closed),
                close_mean=closed.mean(), close_win=(closed>0).mean(), close_p05=closed.quantile(.05),
                base_close_mean=base_closed.mean(), base_close_win=(base_closed>0).mean(), base_close_p05=base_closed.quantile(.05),
                wait_days=frame.wait_days.median(), base_opportunity_mean=resolved.base_allocation_return.mean(),
                opportunity_mean=resolved.allocation_return.mean(), delta=resolved.delta.mean(),
                avoided_losses=int(skipped.base_allocation_return.lt(0).sum()),
                missed_winners=int(skipped.base_allocation_return.gt(0).sum()),
                missed_winners_ge_10=int(skipped.base_net_return.ge(.10).sum()),
                avoid_loss_contribution=-skipped.loc[skipped.base_allocation_return.lt(0),'base_allocation_return'].sum()/max(1,len(resolved)),
                missed_gain_contribution=skipped.loc[skipped.base_allocation_return.gt(0),'base_allocation_return'].sum()/max(1,len(resolved)),
                both_closed=len(both_closed), both_closed_delta=(both_closed.net_return-both_closed.base_net_return).mean())


def summarize(tape, calendar, cutoff):
    summaries, periods, reasons, annual = [],[],[],[]
    days = pd.DatetimeIndex(calendar)
    days = days[(days>=source.START)&(days<=pd.Timestamp(cutoff))]
    for (h,bp,mode), frame in tape.groupby(['horizon','bp','mode']):
        keys = dict(horizon=h,bp=bp,mode=mode)
        resolved = frame.loc[frame.delta.notna()]
        delta = resolved.groupby(pd.to_datetime(resolved.signal_date)).delta.agg(['mean','size'])
        ci = calendar_bootstrap(delta['mean'],days,weights=delta['size'],samples=5000,seed=20261108,block_length=60)
        stats = metrics(frame)
        if not np.isclose(ci['estimate'],stats['delta'],rtol=0,atol=1e-12):
            raise ValueError('bootstrap population differs from arithmetic estimate')
        summaries.append(dict(**keys,**stats,lower=ci['lower'],upper=ci['upper'],p_centered=ci['p_centered']))
        years = pd.to_datetime(frame.signal_date).dt.year
        for name,(lo,hi) in source.PERIODS.items():
            periods.append(dict(**keys,period=name,**metrics(frame[years.between(lo,hi)])))
        for year,part in frame.groupby(years):
            annual.append(dict(**keys,year=year,**metrics(part)))
        for status,part in frame.groupby('status'):
            reasons.append(dict(**keys,status=status,**metrics(part)))
    summary = pd.DataFrame(summaries)
    main = summary.horizon.eq(20)&summary.bp.eq(20)
    summary['holm_primary'] = np.nan
    summary.loc[main,'holm_primary'] = holm_adjust(summary.loc[main,'p_centered'].tolist())
    return dict(summary=summary,periods=pd.DataFrame(periods),annual=pd.DataFrame(annual),reasons=pd.DataFrame(reasons))


def main():
    if (OUTPUT/'input-freeze.json').exists():
        raise FileExistsError('preserve prior run')
    ids,paths,calendar,cutoff = lock_inputs()
    _write_json(OUTPUT/'input-freeze.json',dict(inputs={str(Path(p).relative_to(ROOT)):v for p,v in ids.items()},
        cutoff=cutoff.isoformat(),modes=MODES,stage='before_retest_outcomes'))
    origins = baseline(cutoff)
    print(f'Retest cutoff {cutoff}; {len(origins):,} baseline branch-anchors.',flush=True)
    tape = compute(paths,calendar,origins)
    tables = summarize(tape,calendar,cutoff)
    tape.to_parquet(OUTPUT/'paired-events.parquet',index=False)
    for name,frame in tables.items():
        frame.to_csv(OUTPUT/f'{name}.csv',index=False)
    source.verify_ids(ids)
    _write_json(OUTPUT/'complete.json',dict(status='complete',cutoff=cutoff.isoformat(),comparisons=len(tape),
        hashes={p.name:sha256_file(p) for p in OUTPUT.iterdir() if p.is_file() and p.suffix in ('.csv','.parquet','.json')}))
    print(f'Retest complete: {len(tape):,} paired dispositions.',flush=True)


if __name__=='__main__':
    main()
