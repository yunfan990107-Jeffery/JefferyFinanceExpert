"""Single borrowed D23 stop, same frozen B1 entries; no percentage search."""
from copy import copy
from pathlib import Path
import json
import time

import numpy as np
import pandas as pd

from core.quant.contracts import Fill,OrderSide
from core.quant.engine.portfolio import Portfolio
from core.strategy_three.controls import _manifest_parts
from core.strategy_three.exit_study import COHORTS,point
from core.strategy_three.study import OUTPUT,metrics
from core.strategy_two.analysis import block_interval,holm
from core.strategy_two.events import StockReplay
from core.strategy_two.inputs import ROOT,sha256_file,_write_json


def stop_horizon(replay,signal_date):
    probe=replay.event(signal_date,horizon=20,include_trace=True)
    if probe['entry_date'] is None:
        return 20,'rejected_entry'
    portfolio=Portfolio(initial_capital=1_000_000_000.)
    buy=Fill(**probe['fills'][0])
    portfolio.on_new_trading_day(buy.trade_date);portfolio.apply_fill(buy)
    book=copy(replay.book_template);book._entitlements,book.events={},[]
    entry_i=replay.day_index[buy.trade_date]
    for i in range(entry_i,min(entry_i+20,len(replay.calendar))):
        day=replay.calendar[i]
        if i>entry_i:
            portfolio.on_new_trading_day(day);book.on_day_start(day,portfolio)
        if day in replay.actions_by_record:
            original=book._actions;book._actions=replay.actions_by_record[day]
            book.capture_record_date(day,portfolio);book._actions=original
        bar=replay.bars.get(i)
        if bar is not None and float(bar['close'])<=portfolio.positions[replay.code].average_cost*.93:
            return i-entry_i+1,'stop7'
    return 20,'time_limit'


def audit_trace(replay,event):
    fills=[Fill(**f) for f in event['fills']]
    if event['status']=='rejected':
        assert not fills
        return
    assert fills and fills[0].side==OrderSide.BUY
    portfolio=Portfolio(initial_capital=1_000_000_000.)
    book=copy(replay.book_template);book._entitlements,book.events={},[]
    start=replay.day_index[event['entry_date']]
    end=replay.day_index[event['exit_date']] if event['status']=='closed' else len(replay.calendar)-1
    by_date={}
    for fill in fills:
        by_date.setdefault(fill.trade_date,[]).append(fill)
    for i in range(start,end+1):
        day=replay.calendar[i];portfolio.on_new_trading_day(day)
        if i>start:
            book.on_day_start(day,portfolio)
        for fill in by_date.get(day,[]):
            if fill.side==OrderSide.SELL:
                assert fill.trade_date>event['entry_date'] and fill.trade_date>event['exit_signal_date']
            portfolio.apply_fill(fill)
        if day in replay.actions_by_record:
            original=book._actions;book._actions=replay.actions_by_record[day]
            book.capture_record_date(day,portfolio);book._actions=original
    rights=sum(e.stock_shares for e in book._entitlements.values() if not e.stock_accrued)
    remaining=portfolio.positions[replay.code].total_shares+rights
    cash=sum(e.cash_amount for e in book._entitlements.values())
    assert remaining==event['remaining_shares']
    assert np.isclose(cash,event['cash_dividends'],rtol=0,atol=1e-8)
    for slip,schedule in ((10,replay.schedule),(20,replay.stress)):
        debit,proceeds=0.,0.
        for fill in fills:
            model=schedule.at(fill.trade_date);raw=float(replay.bars[replay.day_index[fill.trade_date]]['open'])
            price=model.fill_price(fill.side,raw);fee=model.costs(fill.side,price,fill.quantity).total
            if slip==10:
                assert np.isclose(fill.price,price,rtol=0,atol=1e-10)
                assert np.isclose(fill.commission+fill.stamp_duty+fill.transfer_fee,fee,rtol=0,atol=1e-8)
            if fill.side==OrderSide.BUY:
                debit+=fill.quantity*price+fee
            else:
                proceeds+=fill.quantity*price-fee
        if event['status']=='closed':
            assert np.isclose((proceeds+cash-debit)/debit,event[f'return_{slip}'],rtol=0,atol=1e-10)


def run():
    previous=OUTPUT/'exit-v1';output=OUTPUT/'stop7-v1'
    if output.exists():
        raise FileExistsError('fresh output required')
    old=json.loads((previous/'manifest.json').read_text(encoding='utf-8'))
    assert old['status']=='complete'
    for name,digest in old['source_identities'].items():
        assert sha256_file(Path(name))==digest,name
    for name,digest in old['output_hashes'].items():
        assert sha256_file(previous/name)==digest,name
    bundle=Path(old['source_bundle']);parent=json.loads((bundle/'manifest.json').read_text(encoding='utf-8'))
    paths=_manifest_parts(bundle,parent)
    identities={str(p):sha256_file(p) for p in (Path(__file__),OUTPUT/'STOP7-PROTOCOL.md',previous/'manifest.json',
        previous/'cohort.parquet',previous/'summary.csv',ROOT/'core/strategy_two/events.py',ROOT/'core/strategy_three/exit_study.py')}
    output.mkdir(parents=True)
    manifest=dict(status='running',parts=[],source_identities=identities,previous_run=str(previous),
        cohort_counts=old['cohort_counts'],evaluation_signal_end=old['evaluation_signal_end'],
        sole_candidate='stop7_h20',percentage_search=False,full_cost_resimulation_20bp=False,
        historical_exploratory=True,goal_complete=False,fill_cash_rights_audited=False)
    _write_json(output/'manifest.json',manifest)
    started=time.monotonic()
    try:
        cohort=pd.read_parquet(previous/'cohort.parquet')
        cohort['signal_date']=pd.to_datetime(cohort.signal_date).dt.date
        tasks=dict(tuple(cohort.groupby('ts_code',sort=False)))
        actions=pd.read_parquet(bundle/'actions.parquet');action_map=dict(tuple(actions.groupby('ts_code',sort=False)))
        master=pd.read_parquet(bundle/'master.parquet')
        delist={r.ts_code:None if pd.isna(r.delist_date) else pd.Timestamp(r.delist_date).date() for r in master.itertuples(index=False)}
        calendar=[pd.Timestamp(d).date() for d in old['calendar']]
        for index,path in enumerate(paths):
            frame=pd.read_parquet(path);rows=[]
            for code,stock in frame.groupby('ts_code',sort=True):
                if code not in tasks:
                    continue
                replay=StockReplay(stock,calendar,action_map.get(code),delist_date=delist.get(code))
                for task in tasks[code].itertuples(index=False):
                    h,reason=stop_horizon(replay,task.signal_date)
                    event=replay.event(task.signal_date,horizon=h,include_trace=True)
                    expected=None if pd.isna(task.entry_date) else pd.Timestamp(task.entry_date).date()
                    assert event['entry_date']==expected and event['entry_quantity']==task.entry_quantity
                    audit_trace(replay,event)
                    rows.append(dict(cohort=task.cohort,policy='stop7_h20',trigger_reason=reason,**event))
            if rows:
                target=output/f'events-{index:04d}.parquet';pd.DataFrame(rows).to_parquet(target,index=False)
                manifest['parts'].append(dict(path=target.name,rows=len(rows),sha256=sha256_file(target)))
            _write_json(output/'manifest.json',manifest)
            print(json.dumps(dict(phase='stop7',parts=index+1,events=sum(p['rows'] for p in manifest['parts']))),flush=True)
        events=pd.concat([pd.read_parquet(output/p['path']) for p in manifest['parts']],ignore_index=True)
        assert len(events)==len(cohort)
        events['signal_date']=pd.to_datetime(events.signal_date).dt.date
        for slip in (10,20):
            cohort[f'base{slip}']=point(cohort,slip)
            events[f'point{slip}']=point(events,slip)
        events=events.merge(cohort[['cohort','ts_code','signal_date','base10','base20']],on=['cohort','ts_code','signal_date'],validate='one_to_one')
        events['increment_10']=events.point10-events.base10
        rows,annual=[],[]
        for name in COHORTS:
            group=events.loc[events.cohort.eq(name)]
            stats=block_interval(group,[d for d in calendar if str(d)<=old['evaluation_signal_end']],seed=20261026)
            row=dict(cohort=name,policy='stop7_h20',**metrics(group),delta_vs_h20=stats['mean'],ci_low=stats['low'],ci_high=stats['high'],p_value=stats['p_value'],
                date_equal_net_10=float(group.groupby('signal_date').point10.mean().mean()))
            positives=0
            for year in range(2016,2027):
                part=group.loc[pd.to_datetime(group.signal_date).dt.year.eq(year)]
                item=dict(cohort=name,policy='stop7_h20',year=year,**metrics(part))
                annual.append(item);positives+=int(2021<=year<=2025 and (item['mean_net_10'] or 0)>0)
            row['positive_years_2021_2025']=positives;rows.append(row)
        previous_summary=pd.read_csv(previous/'summary.csv')
        family=previous_summary.loc[previous_summary.policy.ne('fixed20'),['cohort','policy','p_value']].to_dict(orient='records')
        combined=family+[{k:r[k] for k in ('cohort','policy','p_value')} for r in rows]
        adjusted=holm([r['p_value'] for r in combined],family_size=22)
        for record,p in zip(combined,adjusted):
            record['global_holm_22']=p
        for row,p in zip(rows,adjusted[-2:]):
            row['global_holm_22']=p
            row['candidate_pass']=bool((row['mean_net_10'] or 0)>=.02 and (row['win_rate'] or 0)>=.5 and (row['profit_factor'] or 0)>=1.3
                and (row['mean_net_20'] or 0)>0 and row['closed_trades']>=500 and row['signal_days']>=100
                and row['positive_years_2021_2025']>=4 and (row['ci_low'] or 0)>0 and p<.05 and row['date_equal_net_10']>0)
        pd.DataFrame(rows).to_csv(output/'summary.csv',index=False)
        pd.DataFrame(annual).to_csv(output/'annual.csv',index=False)
        pd.DataFrame(combined).to_csv(output/'global-testing-family.csv',index=False)
        events.to_parquet(output/'paired-events.parquet',index=False)
        for name,digest in identities.items():
            assert sha256_file(Path(name))==digest,name
        names=('summary.csv','annual.csv','global-testing-family.csv','paired-events.parquet')
        manifest.update(status='complete',elapsed_seconds=round(time.monotonic()-started,3),events=len(events),fill_cash_rights_audited=True,
            output_hashes={n:sha256_file(output/n) for n in names},candidate_passes=sum(r['candidate_pass'] for r in rows))
        _write_json(output/'manifest.json',manifest);return manifest
    except Exception as error:
        manifest.update(status='failed',error=f'{type(error).__name__}: {error}')
        _write_json(output/'manifest.json',manifest);raise


if __name__=='__main__':
    result=run();print(json.dumps({k:result[k] for k in ('status','events','candidate_passes','elapsed_seconds')}),flush=True)
