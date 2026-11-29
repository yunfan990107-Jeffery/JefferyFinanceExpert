"""D54 separate census, all-window, industry mapping and estimator audit."""
from pathlib import Path
import argparse
import xml.etree.ElementTree as ET
import numpy as np
import pandas as pd
import duckdb

from core.quant.engine.costs import CostModel
from core.quant.research import strategy_one_d33_rank as r
from core.quant.research.strategy_one_d54 import OUTPUT, D52, D53, PERIODS
from core.quant.research.double5_sector import CONTRASTS
from core.quant.research.calendar_statistics import calendar_bootstrap, holm_adjust
from core.quant.research.execution_budget_review import verify_archive
from core.quant.research.strategy_one_d50 import read_json


def audit_census(signals, events, calendar):
    lookup = dict(zip(pd.DatetimeIndex(calendar), range(len(calendar))))
    expected = []
    for code, g in signals.loc[signals.is_entry_eligible.eq(True)].groupby('ts_code'):
        last = -21
        for day in sorted(g.trade_date):
            ordinal = lookup[day]
            if ordinal >= last + 21:
                expected.append((code, day, ordinal))
                last = ordinal
    actual = [(x.ts_code, x.trade_date, x.ordinal) for x in events.itertuples()]
    if sorted(actual) != sorted(expected) or len(actual) != len(set(actual)):
        raise ValueError('D54 census/cooldown mismatch')
    return len(actual)


def audit_labels(quotes, events, calendar):
    dates = pd.DatetimeIndex(calendar)
    costs = CostModel.load_defaults()
    ratio = ((1 - costs.slippage_rate) / (1 + costs.slippage_rate)
        * (1 - costs.commission_rate - costs.stamp_duty_rate - costs.transfer_fee_rate)
        / (1 + costs.commission_rate + costs.transfer_fee_rate))
    checked = 0
    by_code = {c: e for c, e in events.groupby('ts_code')}
    for code, raw in quotes.groupby('ts_code'):
        e = by_code.get(code)
        if e is None or e.empty:
            continue
        g = raw.assign(trade_date=pd.to_datetime(raw.trade_date)).set_index('trade_date').reindex(dates)
        i = e.ordinal.to_numpy(int)
        windows = i[:, None] + np.arange(1, 22)
        within = windows[:, -1] < len(dates)
        window = np.minimum(windows, len(dates)-1)
        op = (g.open * g.adj_factor).to_numpy(float)[window]
        cl = (g.close * g.adj_factor).to_numpy(float)[window]
        good = within & np.isfinite(op).all(axis=1) & np.isfinite(cl).all(axis=1)
        good &= (op > 0).all(axis=1) & (cl > 0).all(axis=1)
        gross = op[:, -1] / op[:, 0] - 1
        close_gross = cl[:, -1] / cl[:, 0] - 1
        path = np.column_stack([np.ones(len(e)), cl[:, :20]/op[:, :1], gross+1])
        expected = np.column_stack([gross, (1+gross)*ratio-1, close_gross, (1+close_gross)*ratio-1,
            np.max(1-path/np.maximum.accumulate(path, axis=1), axis=1), path.max(axis=1)-1, path.min(axis=1)-1])
        expected[~good] = np.nan
        fields = ['gross_return','net_return','close_gross_return','close_net_return','drawdown','favorable','adverse']
        if not np.allclose(e[fields], expected, equal_nan=True, rtol=1e-10, atol=1e-12):
            raise ValueError('D54 price observation mismatch: '+code)
        for offset, field in [(1,'entry_date'),(21,'exit_date')]:
            target = np.full(len(e), np.datetime64('NaT','ns'), dtype='datetime64[ns]')
            valid = i+offset < len(dates)
            target[valid] = dates.to_numpy()[i[valid]+offset]
            if not np.array_equal(pd.to_datetime(e[field]).to_numpy(), target, equal_nan=True):
                raise ValueError('D54 price window dates')
        for offset, field in [(1,'entry_obstacle'), (21,'exit_obstacle')]:
            rows = g.iloc[np.minimum(i+offset,len(g)-1)]
            blocked = rows.is_suspended.ne(False).to_numpy(copy=True)
            if offset == 1:
                blocked |= (rows.is_entry_eligible.ne(True) | rows.up_limit.isna()
                    | rows.open.ge(rows.up_limit*(1-1e-9))).to_numpy()
            else:
                blocked |= (rows.down_limit.isna() | rows.open.le(rows.down_limit*(1+1e-9))).to_numpy()
            blocked |= i+offset >= len(g)
            if not np.array_equal(e[field].to_numpy(), blocked):
                raise ValueError('D54 price endpoint obstacles')
        checked += len(e)
    return checked


def audit_benchmarks(events, daily, calendar):
    """D53 source makes BOTH benchmarks missing if either path is incomplete."""
    checked=0
    for code,g in daily.groupby('index_code'):
        e=events.loc[events.index_code.eq(code)]
        if e.empty:
            continue
        g=g.set_index('trade_date').reindex(calendar)
        window=e.ordinal.to_numpy(int)[:,None]+np.arange(2,22)
        within=window[:,-1]<len(calendar)
        idx=np.minimum(window,len(calendar)-1)
        raw_sector=g.daily_return.to_numpy(float)[idx]
        raw_market=g.market_return.to_numpy(float)[idx]
        good=within&np.isfinite(raw_sector).all(axis=1)&np.isfinite(raw_market).all(axis=1)
        sector=np.prod(1+raw_sector,axis=1)-1
        market=np.prod(1+raw_market,axis=1)-1
        sector[~good]=np.nan;market[~good]=np.nan
        if not np.allclose(e[['sector_return','market_return']],np.column_stack([sector,market]),equal_nan=True,atol=1e-11):
            raise ValueError('D54 aligned industry benchmark')
        checked+=len(e)
    return checked


def review():
    if (OUTPUT/'manifest.json').exists():
        print('[D54 review] sealed', verify_archive(OUTPUT)); return
    registry = read_json(OUTPUT/'registry.json')
    sources = dict(registry['source_hashes'], **registry['code_hashes'],
                   **read_json(OUTPUT/'snapshot_hashes.json'))
    for path, expected in sources.items():
        if r._sha256(Path(path)) != expected:
            raise ValueError('D54 input/code drift '+path)
    if r._sha256(OUTPUT/'SPEC.md') != registry['spec_sha256']:
        raise ValueError('D54 specification drift')
    verify_archive(D52); verify_archive(D53)
    events = pd.read_parquet(OUTPUT/'events.parquet')
    calendar = pd.DatetimeIndex(pd.read_csv(OUTPUT/'calendar.csv',parse_dates=['trade_date']).trade_date)
    signals = pd.read_parquet(OUTPUT/'signal_census.parquet')
    count = audit_census(signals, events, calendar)
    parity = pd.read_csv(OUTPUT/'raw_signal_parity.csv')
    if parity[['missing','extra']].to_numpy().any() or parity.frozen.sum() != len(signals):
        raise ValueError('D54 production raw signal parity')
    checked = 0
    for path in read_json(OUTPUT/'snapshot_hashes.json'):
        quotes = pd.read_parquet(path)
        checked += audit_labels(quotes, events.loc[events.ts_code.isin(quotes.ts_code.unique())], calendar)
    if checked != count:
        raise ValueError('D54 price audit coverage')
    print('[D54 review] all stock windows checked', checked, flush=True)
    c = duckdb.connect()
    try:
        c.register('events', events[['ts_code','trade_date']])
        c.register('members', pd.read_parquet(OUTPUT/'industry_members.parquet'))
        mapping = c.execute("""SELECT e.ts_code,e.trade_date,m.index_code FROM events e LEFT JOIN members m
            ON e.ts_code=m.ts_code AND e.trade_date>=m.in_date
            AND (m.out_date IS NULL OR e.trade_date<m.out_date)""").df()
    finally:
        c.close()
    keys=['ts_code','trade_date']
    pd.testing.assert_frame_equal(events[keys+['index_code']].sort_values(keys).reset_index(drop=True),
        mapping.sort_values(keys).reset_index(drop=True),check_dtype=False)
    # Independent primitive means and fixed state classification on every industry day.
    saved = pd.read_parquet(OUTPUT/'sector_states.parquet')
    daily = pd.read_parquet(D52/'daily_inputs.parquet')
    cycles = pd.read_parquet(D52/'sector_features.parquet')
    states = []
    for code,g in daily.groupby('index_code'):
        g=g.set_index('trade_date').reindex(calendar)
        ret=g.daily_return.to_numpy(float)
        price=100*np.cumprod(1+np.nan_to_num(ret,nan=0.))
        ma={}
        for n in (20,60):
            ma[n]=np.r_[np.full(n-1,np.nan),np.convolve(price,np.ones(n)/n,mode='valid')]
        ready=np.r_[np.zeros(64,bool),np.convolve(np.isfinite(ret).astype(int),np.ones(65),mode='valid')==65]
        cy=cycles.loc[cycles.index_code.eq(code)].set_index('trade_date').reindex(calendar)
        ready &= cy.w_ready.eq(True).to_numpy()
        lag20=np.r_[np.full(5,np.nan),ma[20][:-5]];lag60=np.r_[np.full(5,np.nan),ma[60][:-5]]
        up=ready&(price>ma[20])&(ma[20]>ma[60])&(ma[20]>lag20)&(ma[60]>lag60)&cy.weekly_trend.eq(True).to_numpy()
        down=ready&(price<ma[20])&(ma[20]<ma[60])&(ma[20]<lag20)&(ma[60]<lag60)
        r20=np.r_[np.full(20,np.nan),price[20:]/price[:-20]-1]
        r60=np.r_[np.full(60,np.nan),price[60:]/price[:-60]-1]
        age=0;groups=[]
        for i in range(len(calendar)):
            age=age+1 if up[i] else 0
            group=('unknown' if not ready[i] else 'extended_up' if up[i] and (r20[i]>.10 or r60[i]>.20)
                else 'early_up' if up[i] and age<=20 else 'established_up' if up[i] else 'weak' if down[i] else 'range')
            groups.append(group)
        s=saved.loc[saved.index_code.eq(code)].set_index('trade_date').reindex(calendar)
        if not np.array_equal(s['group'],groups) or not np.allclose(s[['price','ma20','ma60','return20','return60']],
                np.column_stack([price,ma[20],ma[60],r20,r60]),equal_nan=True,rtol=1e-10,atol=1e-10):
            raise ValueError('D54 independent industry states '+code)
        states.append(pd.DataFrame(dict(index_code=code,trade_date=calendar,group=groups)))
    lookup=pd.concat(states).set_index(['index_code','trade_date'])['group']
    expected=lookup.reindex(pd.MultiIndex.from_frame(events[['index_code','trade_date']])).fillna('unknown')
    if not np.array_equal(events['group'],expected):
        raise ValueError('D54 event state join')
    # Close/close benchmark alignment: compound returns t+2 through t+21.
    audit_benchmarks(events,daily,calendar)
    if not np.allclose(events.close_excess,events.close_net_return-events.sector_return,equal_nan=True,atol=1e-12):
        raise ValueError('D54 excess arithmetic')
    traces=pd.read_parquet(OUTPUT/'daily_contrasts.parquet')
    eligible=events.loc[events.group.ne('unknown')].copy()
    eligible['mean']=eligible.net_return
    eligible['win']=eligible.net_return.gt(0).astype(float).where(eligible.net_return.notna())
    eligible['excess']=eligible.close_excess
    industries=eligible.groupby(['trade_date','index_code','group'])[['mean','win','excess']].mean().reset_index()
    intervals=pd.read_csv(OUTPUT/'intervals.csv',float_precision='round_trip')
    for contrast,(high,low) in CONTRASTS.items():
        saved_trace=traces.loc[traces.contrast.eq(contrast)].set_index('trade_date')
        for metric in ('mean','win','excess'):
            h=industries.loc[industries.group.isin(high)].groupby('trade_date')[metric]
            l=industries.loc[industries.group.isin(low)].groupby('trade_date')[metric]
            delta=(h.mean()-l.mean()).where(h.count().ge(3)&l.count().ge(3))
            if not np.allclose(saved_trace[metric],delta.reindex(saved_trace.index),equal_nan=True,atol=1e-12):
                raise ValueError('D54 industry/day equal weighting')
            for period,lo,hi in PERIODS:
                dates=calendar[(calendar.year>=lo)&(calendar.year<=hi)]
                result=calendar_bootstrap(delta,dates,block_length=60,samples=1000,seed=7)
                row=intervals.loc[intervals.contrast.eq(contrast)&intervals.metric.eq(metric)&intervals.period.eq(period)].iloc[0]
                for field in ('estimate','lower','upper','p_centered'):
                    if not np.isclose(row[field],result[field] if result[field] is not None else np.nan,equal_nan=True,atol=1e-12):
                        raise ValueError('D54 resampling reproducibility')
    if len(intervals)!=45 or not np.allclose(intervals.holm_p,holm_adjust(intervals.p_centered),equal_nan=True,atol=1e-12):
        raise ValueError('D54 Holm45')
    summary=pd.read_csv(OUTPUT/'summary.csv',float_precision='round_trip')
    for row in summary.itertuples():
        part=events if row.sample=='all_observations' else events.loc[~events.entry_obstacle&~events.exit_obstacle]
        if row.period!='all':
            _,lo,hi=next(p for p in PERIODS if p[0]==row.period)
            part=part.loc[part.trade_date.dt.year.between(lo,hi)]
        if row.group=='known': part=part.loc[part.group.ne('unknown')]
        elif row.group=='all_up': part=part.loc[part.group.isin(['early_up','established_up','extended_up'])]
        elif row.group!='all': part=part.loc[part.group.eq(row.group)]
        values=part.net_return.dropna().to_numpy(float)
        if row.events!=len(part) or row.mature!=len(values):
            raise ValueError('D54 summary counts')
        metrics=dict(win_rate=np.mean(values>0) if len(values) else np.nan,
            mean_return=np.mean(values) if len(values) else np.nan,
            median_return=np.median(values) if len(values) else np.nan,
            close_excess=part.close_excess.mean(),mean_drawdown=part.drawdown.mean())
        if any(not np.isclose(getattr(row,k),v,equal_nan=True,atol=1e-12) for k,v in metrics.items()):
            raise ValueError('D54 summary values')
    r._write_json(OUTPUT/'independent_review.json',dict(status='passed',events=count,
        all_stock_windows=checked,all_industry_days=len(saved),comparisons=45,
        review_sha256=r._sha256(Path(__file__)),method='separate vector windows/convolution/census/mapping and estimator checks'))
    print('[D54 review] passed',count,'events;',len(saved),'industry days; 45 contrasts',flush=True)


def seal():
    if (OUTPUT/'manifest.json').exists():
        print('[D54] sealed',verify_archive(OUTPUT)); return
    review()
    suites=list(ET.parse(OUTPUT/'regression.xml').getroot().iter('testsuite'))
    if not suites or any(int(s.get('failures',0))+int(s.get('errors',0)) for s in suites):
        raise ValueError('D54 regression failed')
    report=Path('docs/quant/strategies/strategy-01-double5-cash-value-breadth/double5-sector-findings-2026-10-19.md')
    if not report.exists() or not (OUTPUT/'README.md').exists():
        raise ValueError('D54 report missing')
    registry=read_json(OUTPUT/'registry.json')
    sources=dict(registry['source_hashes'],**read_json(OUTPUT/'snapshot_hashes.json'))
    for p in (report,Path('tests/quant/research/test_double5_sector.py')):
        sources[str(p)]=r._sha256(p)
    outputs,invalid={},{}
    for p in OUTPUT.rglob('*'):
        if p.is_file() and p!=OUTPUT/'manifest.json':
            key=p.relative_to(OUTPUT).as_posix()
            (invalid if key.startswith('invalid_attempts/') else outputs)[key]=r._sha256(p)
    r._write_json(OUTPUT/'manifest.json',dict(status='completed_exploratory_no_upgrade',formal_strategy='unchanged D23/v3',
        code_hashes=dict(registry['code_hashes'],**{str(Path(__file__)):r._sha256(Path(__file__))}),
        source_hashes=sources,output_hashes=outputs,invalid_attempt_hashes=invalid,
        regression_tests=sum(int(s.get('tests',0)) for s in suites),account_replays=0,
        boundary='standardized adjusted-price observations, not executable strategy PnL; all history seen'))
    print('[D54] sealed',verify_archive(OUTPUT),flush=True)


if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('--seal',action='store_true')
    seal() if parser.parse_args().seal else review()
