"""D52 independent cycle recurrence, forward-window and screen audit."""
from pathlib import Path
import argparse
import json
import xml.etree.ElementTree as ET
import numpy as np
import pandas as pd
from core.quant.research import strategy_one_d33_rank as r
from core.quant.research.strategy_one_d52 import OUTPUT,SOURCE,PERIODS
from core.quant.research.sector_cycle import POLICIES
from core.quant.research.execution_budget_review import verify_archive
from core.quant.research.calendar_statistics import holm_adjust


def _finite_mean(values):
    return float(np.mean(values)) if len(values) and np.isfinite(values).all() else np.nan


def _reference_periods(g,freq):
    g=g.copy();g['price']=100*np.cumprod(1+g.daily_return.fillna(0))
    g['market']=100*np.cumprod(1+g.market_return.fillna(0))
    records=[];closes=[];markets=[];fast=slow=signal=0.
    for period,part in g.groupby(g.trade_date.dt.to_period(freq),sort=True):
        end=period.end_time.normalize()
        if end>g.trade_date.max():
            continue
        valid=part[['daily_return','market_return']].notna().all().all()
        flow=part[['net_flow','large_flow','matched_amount']].notna().all().all() and part.flow_coverage.ge(.8).all() and part.flow_count_coverage.ge(.8).all()
        row=dict(available=end,close=part.price.iloc[-1] if valid else np.nan,
            amount=part.amount.mean(),volume=part.volume.mean(),amount_share=part.amount_share.mean(),
            net_flow=part.net_flow.sum() if flow else np.nan,large_flow=part.large_flow.sum() if flow else np.nan,
            matched_amount=part.matched_amount.sum() if flow else np.nan,
            ready=False,ma=np.nan,dif=np.nan,hist=np.nan,relative=np.nan,hist_pct=np.nan)
        if valid:
            close=float(part.price.iloc[-1]);market=float(part.market.iloc[-1])
            if not closes:
                fast=slow=close;signal=0.
            else:
                fast=2/13*close+11/13*fast;slow=2/27*close+25/27*slow
                signal=.2*(fast-slow)+.8*signal
            closes.append(close);markets.append(market)
            n=13 if freq=='W-FRI' else 6;lag=13 if freq=='W-FRI' else 3
            row.update(ready=len(closes)>=26,ma=_finite_mean(closes[-n:]) if len(closes)>=n else np.nan,
                dif=fast-slow,hist=fast-slow-signal)
            if row['ready']:
                row['hist_pct']=row['hist']/close
                row['relative']=close/closes[-lag-1]-market/markets[-lag-1]
        else:
            closes=[];markets=[]
        previous=records[-4:]
        for field in ('volume','amount'):
            denominator=_finite_mean([x[field] for x in previous]) if len(previous)==4 else np.nan
            row[field+'_ratio']=row[field]/denominator if denominator>0 else np.nan
        row['share_change4']=row['amount_share']/records[-4]['amount_share']-1 if len(records)>=4 else np.nan
        last=(*records[-3:],row)
        denominator=sum(x['matched_amount'] for x in last) if len(last)==4 else np.nan
        row['flow4']=sum(x['net_flow'] for x in last)/denominator if denominator>0 else np.nan
        row['large_flow4']=sum(x['large_flow'] for x in last)/denominator if denominator>0 else np.nan
        records.append(row)
    return pd.DataFrame(records)


def validate_cycles(daily,saved):
    data=daily.copy();data.trade_date=pd.to_datetime(data.trade_date)
    calendar=pd.DatetimeIndex(sorted(data.trade_date.unique()),name='trade_date')
    expected=[]
    fields=['close','ma','dif','hist','relative','hist_pct','volume_ratio','amount_ratio','share_change4','flow4','large_flow4','ready']
    for code,group in data.groupby('index_code',sort=True):
        g=group.set_index('trade_date').reindex(calendar).reset_index()
        part=pd.DataFrame({'trade_date':calendar,'index_code':code})
        for prefix,freq in [('w','W-FRI'),('m','M')]:
            reference=_reference_periods(g,freq)
            position=np.searchsorted(reference.available.to_numpy(),calendar.to_numpy(),side='right')-1
            for field in ['available',*fields]:
                values=reference[field].reindex(position).reset_index(drop=True)
                part[prefix+'_'+field]=values.to_numpy()
            part[prefix+'_ready']=part[prefix+'_ready'].eq(True)
        part['weekly_trend']=part.w_ready & part.w_close.gt(part.w_ma) & part.w_hist.gt(0) & part.w_dif.gt(0)
        part['dual_trend']=part.weekly_trend & part.m_ready & part.m_close.gt(part.m_ma) & part.m_hist.gt(0)
        part['weekly_volume']=part.weekly_trend & part.w_volume_ratio.gt(1)&part.w_amount_ratio.gt(1)
        part['weekly_flow']=part.weekly_trend & part.w_flow4.gt(0)&part.w_large_flow4.gt(0)
        expected.append(part)
    expected=pd.concat(expected,ignore_index=True).sort_values(['index_code','trade_date']).reset_index(drop=True)
    saved=saved.sort_values(['index_code','trade_date']).reset_index(drop=True)
    if len(saved)!=len(expected) or not saved[['index_code','trade_date']].equals(expected[['index_code','trade_date']]):
        raise ValueError('cycle date coverage')
    quantities=['w_relative','m_relative','w_hist_pct','w_share_change4','w_flow4']
    ranks=expected.groupby('trade_date')[quantities].rank(pct=True)
    expected['sector_price_score']=ranks.iloc[:,:4].mean(axis=1).where(ranks.iloc[:,:4].notna().all(axis=1))
    expected['sector_flow_score']=ranks.mean(axis=1).where(ranks.notna().all(axis=1))
    for key in expected:
        if key in ('index_code','trade_date'):
            continue
        if key.endswith('available'):
            valid=pd.to_datetime(saved[key]).equals(pd.to_datetime(expected[key]))
        elif expected[key].dtype==bool:
            valid=np.array_equal(saved[key],expected[key])
        else:
            valid=np.allclose(saved[key],expected[key],rtol=1e-10,atol=1e-11,equal_nan=True)
        if not valid:
            raise ValueError('cycle independent recurrence: '+key)
    return len(expected)


def validate_forward(daily,saved):
    data=daily.copy();data.trade_date=pd.to_datetime(data.trade_date)
    dates=pd.DatetimeIndex(sorted(data.trade_date.unique()))
    lookup=saved.set_index(['index_code','trade_date'])
    checked=0
    for code,g in data.groupby('index_code'):
        g=g.set_index('trade_date').reindex(dates)
        for i,day in enumerate(dates):
            row=lookup.loc[(code,day)]
            for h in (20,60):
                target=dates[i+h+1] if i+h+1<len(dates) else pd.NaT
                if not ((pd.isna(row[f'target{h}']) and pd.isna(target)) or row[f'target{h}']==target):
                    raise ValueError('forward target date')
                future=g.iloc[i+2:i+h+2]
                expected=(np.prod(1+future.daily_return)-np.prod(1+future.market_return)
                    if len(future)==h and future[['daily_return','market_return']].notna().all().all() else np.nan)
                if not np.isclose(row[f'forward{h}'],expected,rtol=1e-10,atol=1e-11,equal_nan=True):
                    raise ValueError('forward return window')
            checked+=1
    if checked!=len(saved):
        raise ValueError('forward coverage')
    return checked


def _check_bootstrap(row,values,calendar):
    a=values.reindex(calendar).to_numpy(float);valid=np.isfinite(a);count=int(valid.sum())
    if row.observed_dates!=count:
        raise ValueError('bootstrap observation coverage')
    if count<2:
        if pd.notna(row.estimate) and count==0:
            raise ValueError('empty bootstrap estimate')
        return
    mean=float(a[valid].mean());num=np.where(valid,a,0.);weight=valid.astype(float)
    rng=np.random.default_rng(7);length=min(60,len(a));draws=[]
    for _ in range(1000):
        start=rng.integers(0,len(a)-length+1,size=int(np.ceil(len(a)/length)))
        indices=(start[:,None]+np.arange(length)).ravel()[:len(a)]
        mass=weight[indices].sum()
        if mass:
            draws.append(num[indices].sum()/mass)
    draws=np.asarray(draws)
    if len(draws)<2:
        return
    wanted=[mean,*np.quantile(draws,[.025,.975]),(1+sum(abs(draws-mean)>=abs(mean)))/1001]
    # All real series have 1000 valid draws; sparse series are accounted explicitly.
    wanted[-1]=(1+sum(abs(draws-mean)>=abs(mean)))/(1+len(draws))
    if not np.allclose([row.estimate,row.lower,row.upper,row.p_centered],wanted,rtol=0,atol=1e-12):
        raise ValueError('bootstrap independent resampling')


def review():
    if (OUTPUT/'manifest.json').exists():
        print('[D52] immutable archive',verify_archive(OUTPUT));return
    registry=json.loads((OUTPUT/'registry.json').read_text(encoding='utf-8'))
    board=json.loads((OUTPUT/'board_registry.json').read_text(encoding='utf-8'))
    for path,digest in dict(registry['code'],**board['code'],**board['sources']).items():
        if r._sha256(Path(path))!=digest:
            raise ValueError('registered source drift: '+path)
    if registry['source_sha256']!=r._sha256(SOURCE) or registry['spec_sha256']!=r._sha256(OUTPUT/'SPEC.md'):
        raise ValueError('source/spec drift')
    data=pd.read_parquet(OUTPUT/'daily_inputs.parquet');features=pd.read_parquet(OUTPUT/'sector_features.parquet')
    cycles=validate_cycles(data,features)
    forward=validate_forward(data,pd.read_parquet(OUTPUT/'board_forward_labels.parquet'))
    panel=pd.read_parquet(OUTPUT/'candidate_panel.parquet');source=pd.read_parquet(SOURCE)
    pd.testing.assert_frame_equal(panel[source.columns].reset_index(drop=True),source.reset_index(drop=True),check_dtype=False)
    stocks=pd.read_csv(OUTPUT/'screen.csv',float_precision='round_trip');selections={}
    for policy in ('baseline',*POLICIES):
        eligible=panel.copy();eligible['screen_score']=eligible.rank_score
        if policy.endswith('_rank'):
            key='sector_price_score' if policy=='sector_price_rank' else 'sector_flow_score'
            eligible['screen_score']=.75*eligible.rank_score+.25*eligible[key].fillna(.5)
        elif policy!='baseline':
            eligible=eligible.loc[eligible[policy].eq(True)]
        chosen=eligible.sort_values(['trade_date','screen_score','ts_code'],ascending=[True,False,True]).groupby('trade_date').head(3)
        saved=pd.read_csv(OUTPUT/(policy+'_selection.csv'),float_precision='round_trip');saved.trade_date=pd.to_datetime(saved.trade_date)
        if list(zip(saved.ts_code,saved.trade_date))!=list(zip(chosen.ts_code,chosen.trade_date)):
            raise ValueError('selection replay')
        selections[policy]=chosen
        for row in stocks.loc[stocks.policy.eq(policy)].itertuples():
            _,lo,hi=next(x for x in PERIODS if x[0]==row.period)
            part=chosen.loc[chosen.trade_date.dt.year.between(lo,hi)]
            values=part.loc[part.label_status.eq('closed'),'label_net_return'].dropna()
            expected=[len(part),len(values),len(values)/len(part) if len(part) else np.nan,
                values.gt(0).mean() if len(values) else np.nan,values.mean(),values.median(),values.quantile(.05),values.quantile(.95)]
            if not np.allclose([row.selected,row.closed,row.closed_fraction,row.win_rate,row.mean_return,row.median_return,row.q05,row.q95],expected,equal_nan=True,rtol=0,atol=1e-12):
                raise ValueError('conditional event statistics')
    contrasts=pd.read_parquet(OUTPUT/'board_daily_contrasts.parquet')
    labels=pd.read_parquet(OUTPUT/'board_forward_labels.parquet')
    joined=features.merge(labels,on=['index_code','trade_date'],validate='one_to_one')
    for policy in POLICIES:
        if policy.endswith('_rank'):
            key='sector_price_score' if policy=='sector_price_rank' else 'sector_flow_score'
            pct=joined.groupby('trade_date')[key].rank(pct=True);high=pct.ge(.8);low=pct.le(.2)
        else:
            valid=joined.w_ready.eq(True)
            if policy=='dual_trend':
                valid=valid & joined.m_ready.eq(True)
            if policy=='weekly_flow':
                valid=valid & joined.w_flow4.notna() & joined.w_large_flow4.notna()
            if policy=='weekly_volume':
                valid=valid & joined.w_volume_ratio.notna() & joined.w_amount_ratio.notna()
            high=valid & joined[policy].eq(True);low=valid & joined[policy].eq(False)
        for h in (20,60):
            name=f'forward{h}';target=contrasts.loc[contrasts.policy.eq(policy)&contrasts.horizon.eq(h)].set_index('trade_date')
            hi=joined.loc[high].groupby('trade_date')[name];lo=joined.loc[low].groupby('trade_date')[name]
            for key,values in [('high',hi.mean()),('low',lo.mean()),('high_n',hi.count()),('low_n',lo.count())]:
                # Empty groups are recorded as absent, not artificial zero returns.
                expected=values.reindex(target.index)
                if key.endswith('_n'):
                    expected=expected.where(expected.gt(0))
                if not np.allclose(target[key],expected,equal_nan=True,rtol=0,atol=1e-12):
                    raise ValueError('board daily high/low groups '+key)
            delta=(target.high-target.low).where(target.high_n.ge(3)&target.low_n.ge(3))
            if not np.allclose(delta,target.difference,equal_nan=True,rtol=0,atol=1e-12):
                raise ValueError('board minimum members')
    combined=pd.read_csv(OUTPUT/'combined_intervals.csv',float_precision='round_trip')
    if len(combined)!=72:
        raise ValueError('registered comparison family')
    calendar=pd.DatetimeIndex(sorted(data.trade_date.unique()))
    for row in combined.itertuples():
        _,lo,hi=next(x for x in PERIODS if x[0]==row.period)
        dates=calendar[(calendar.year>=lo)&(calendar.year<=hi)]
        if row.study=='sector_forward':
            values=contrasts.loc[contrasts.policy.eq(row.policy)&contrasts.horizon.eq(row.horizon)].set_index('trade_date').difference
        else:
            values={}
            for policy in ('baseline',row.policy):
                part=selections[policy].loc[selections[policy].label_status.eq('closed')].copy()
                part['value']=part.label_net_return if row.metric=='mean' else part.label_net_return.gt(0).astype(float)
                values[policy]=part.groupby('trade_date').value.mean()
            values=values[row.policy]-values['baseline']
        _check_bootstrap(row,values,dates)
    if not np.allclose(combined.holm72,holm_adjust(combined.p_centered),rtol=0,atol=1e-12,equal_nan=True):
        raise ValueError('Holm72 family')
    baseline=stocks.loc[stocks.policy.eq('baseline')].set_index('period');qualified=[]
    for policy,group in stocks.loc[stocks.policy.ne('baseline')].groupby('policy'):
        valid=all(x.closed>=50 and x.closed_fraction>=.4 and x.win_rate>=baseline.loc[x.period,'win_rate'] and
            x.mean_return>=baseline.loc[x.period,'mean_return'] for x in group.itertuples())
        if valid:
            qualified.append((min(x.mean_return-baseline.loc[x.period,'mean_return'] for x in group.itertuples()),policy))
    expected=[p for _,p in sorted(qualified,key=lambda x:(-x[0],x[1]))[:2]]
    if json.loads((OUTPUT/'account_authorization.json').read_text())['candidates']!=expected:
        raise ValueError('account research authorization')
    r._write_json(OUTPUT/'independent_review.json',dict(status='passed',cycle_rows=cycles,forward_rows=forward,
        candidate_rows=len(panel),comparisons=72,account_candidates=expected,
        review_sha256=r._sha256(Path(__file__)),limitations=['conditional D33 labels','synthetic nontradable sector index',
            'all history observed; not fresh OOS','daily overlapping forward windows; calendar-block inference']))
    print('[D52] independent review passed',cycles,forward,len(panel),72,flush=True)


def seal():
    if (OUTPUT/'manifest.json').exists():
        print('[D52] immutable archive',verify_archive(OUTPUT));return
    checked=json.loads((OUTPUT/'independent_review.json').read_text())
    if checked['status']!='passed' or checked['comparisons']!=72 or checked['review_sha256']!=r._sha256(Path(__file__)):
        raise ValueError('review incomplete or changed')
    suites=list(ET.parse(OUTPUT/'regression.xml').getroot().iter('testsuite'))
    if not suites or any(int(x.get('errors',0))+int(x.get('failures',0)) for x in suites):
        raise ValueError('regression failed')
    report=Path('docs/quant/strategies/strategy-01-double5-cash-value-breadth/sector-cycle-findings-2026-10-18.md')
    for path in (report,OUTPUT/'README.md'):
        if not path.exists():
            raise ValueError('report missing')
    code={str(Path(__file__).with_name(n)):r._sha256(Path(__file__).with_name(n)) for n in
        ('sector_cycle.py','strategy_one_d52.py','sector_forward.py','sector_cycle_review.py')}
    sources={str(p):r._sha256(p) for p in (SOURCE,report,Path('tests/quant/research/test_sector_cycle.py'),
        Path('core/quant/research/calendar_statistics.py'))}
    outputs={};invalid={}
    for p in OUTPUT.rglob('*'):
        if p.is_file() and p.name!='manifest.json':
            key=p.relative_to(OUTPUT).as_posix()
            (invalid if key.startswith('invalid_attempts/') else outputs)[key]=r._sha256(p)
    r._write_json(OUTPUT/'manifest.json',dict(status='completed_exploratory_no_upgrade',formal_strategy='unchanged D23/v3',
        output_hashes=outputs,invalid_attempt_hashes=invalid,source_hashes=sources,code_hashes=code,
        regression_tests=sum(int(x.get('tests',0)) for x in suites),account_replays=0,
        invalid_attempts_are_performance_evidence=False))
    print('[D52] sealed',verify_archive(OUTPUT),flush=True)


if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('--seal',action='store_true')
    seal() if parser.parse_args().seal else review()
