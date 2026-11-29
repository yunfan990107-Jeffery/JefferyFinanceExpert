"""D53 independent prelaunch-state, event, path and weighted-inference checks."""
from pathlib import Path
import argparse
import xml.etree.ElementTree as ET
import numpy as np
import pandas as pd
from core.quant.research import strategy_one_d33_rank as r
from core.quant.research.strategy_one_d53 import OUTPUT,D52,PERIODS,METRICS
from core.quant.research.sector_prelaunch import POLICIES
from core.quant.research.execution_budget_review import verify_archive
from core.quant.research.calendar_statistics import holm_adjust
from core.quant.research.strategy_one_d50 import read_json


def validate_events(frame,events):
    f=frame.copy();base=(f.ready120.eq(True)&f.w_ready.eq(True)&f.weekly_trend.eq(False)
        &f.return5.le(.03)&f.return20.between(-.15,.05)&f.return60.between(-.30,.10)&f.return120.le(.20)
        &f[['return5','return20','return60','return120']].notna().all(axis=1))
    if 'common_pool' in f and not base.equals(f.common_pool):
        raise ValueError('prelaunch common boundary')
    below=f.price.lt(f.prior_high20)
    definitions={
        'quiet_accumulation':(['vol20','vol60','width20','up_amount10','flow_change10'],below,
            f.vol20.lt(.8*f.vol60)&f.width20.le(.08)&f.up_amount10.gt(.55)&f.flow_change10.gt(0)),
        'macd_turn':(['w_hist','w_hist_step','w_hist_step_prev','m_hist_step'],below&f.m_ready.eq(True),
            f.w_hist.lt(0)&f.w_hist_step.gt(0)&f.w_hist_step_prev.gt(0)&f.m_hist_step.ge(0)),
        'breadth_turn':(['breadth20','breadth_change5','flow_change10'],below,
            f.breadth20.le(.5)&f.breadth_change5.ge(.10)&f.flow_change10.gt(0)),
        'flow_lead':(['flow_change10','large_change10','share_ratio5_20'],below,
            f.return20.le(0)&f.flow_change10.gt(0)&f.large_change10.gt(0)&f.share_ratio5_20.gt(1)),
        'early_probe':(['previous_price','previous_high20','daily_return','amount_ratio20'],pd.Series(True,index=f.index),
            f.price.gt(f.prior_high20)&f.previous_price.le(f.previous_high20)&f.daily_return.between(0,.02,inclusive='right')&f.amount_ratio20.ge(1.2))}
    flags={}
    for policy,(fields,extra,condition) in definitions.items():
        eligible=base&extra&f[fields].notna().all(axis=1)
        flags[policy]=eligible&condition
        if not eligible.equals(f['eligible_'+policy]):
            raise ValueError('prelaunch eligibility '+policy)
    quantities=pd.DataFrame(dict(compression=f.vol20/f.vol60.replace(0,np.nan),flow=f.flow_change10,
        weekly=f.w_hist_step/f.w_close,monthly=f.m_hist_step/f.m_close,breadth=f.breadth_change5))
    eligible=base&below&f.m_ready.eq(True)&quantities.notna().all(axis=1)
    ranks=quantities.loc[eligible].groupby(f.loc[eligible,'trade_date']).rank(pct=True)
    ranks['compression']=quantities.loc[eligible].groupby(f.loc[eligible,'trade_date']).compression.rank(pct=True,ascending=False)
    score=ranks.mean(axis=1);pct=score.groupby(f.loc[eligible,'trade_date']).rank(pct=True)
    count=f.loc[eligible].groupby('trade_date').size()
    eligible=eligible&f.trade_date.map(count).ge(10)
    if not eligible.equals(f.eligible_prelaunch_rank):
        raise ValueError('prelaunch rank input coverage')
    flags['prelaunch_rank']=eligible & pct.reindex(f.index).ge(.8)
    expected=[]
    for policy in POLICIES:
        if not flags[policy].equals(f[policy]):
            raise ValueError('prelaunch confirmation '+policy)
        for code,g in f.assign(checked=flags[policy]).sort_values(['index_code','trade_date']).groupby('index_code'):
            previous=False;last=-1000000
            for x in g.itertuples():
                if x.checked and not previous and x.ordinal-last>=60:
                    expected.append((code,x.trade_date,int(x.ordinal),policy))
                    last=x.ordinal
                previous=bool(x.checked)
    actual=[(x.index_code,x.trade_date,int(x.ordinal),x.policy) for x in events.itertuples()]
    if sorted(expected)!=sorted(actual) or len(actual)!=len(set(actual)):
        raise ValueError('prelaunch event rising-edge/cooldown')
    return len(actual)


def validate_labels(daily,saved):
    dates=pd.DatetimeIndex(sorted(daily.trade_date.unique()));checked=0
    for code,g in daily.groupby('index_code',sort=True):
        g=g.set_index('trade_date').reindex(dates);s=saved.loc[saved.index_code.eq(code)].set_index('trade_date').reindex(dates)
        raw=g.daily_return.to_numpy(float);market=g.market_return.to_numpy(float)
        expected_success=np.full(len(g),np.nan)
        for n in (20,60):
            expected=np.full((len(g),6),np.nan)
            for i in range(max(0,len(g)-n-1)):
                future=raw[i+2:i+n+2];reference=market[i+2:i+n+2]
                if not np.isfinite(future).all() or not np.isfinite(reference).all():
                    continue
                value=1.;peak=1.;drawdown=0.;high=0.;low=0.;hit=np.nan
                for age,change in enumerate(future,1):
                    value*=1+change;peak=max(peak,value);drawdown=max(drawdown,1-value/peak)
                    high=max(high,value-1);low=min(low,value-1)
                    if np.isnan(hit) and value>=1.10:
                        hit=float(age)
                total=value-1;excess=total-(np.prod(1+reference)-1)
                expected[i]=[total,excess,drawdown,high,low,hit]
                if n==60:
                    expected_success[i]=float(total>=.15 and excess>=.05 and drawdown<=.10)
            fields=[f'return{n}',f'excess{n}',f'drawdown{n}',f'favorable{n}',f'adverse{n}',f'hit10_{n}']
            if not np.allclose(s[fields].to_numpy(float),expected,equal_nan=True,rtol=1e-10,atol=1e-11):
                raise ValueError('launch forward path')
            target=pd.Series(dates,index=dates).shift(-(n+1))
            if not pd.to_datetime(s[f'target{n}']).equals(target):
                raise ValueError('launch target date')
        if not np.allclose(s.launch60,expected_success,equal_nan=True,rtol=0,atol=0):
            raise ValueError('launch success label')
        checked+=len(s)
    if checked!=len(saved):
        raise ValueError('launch label coverage')
    return checked


def validate_feature_samples(daily,cycles,features,samples=512):
    """Primitive rolling fields sampled; cycle availability and changes exhaustive."""
    keys=['index_code','trade_date']
    saved=features.set_index(keys);raw=cycles.set_index(keys)
    for key in ('w_available','m_available','w_ready','m_ready','weekly_trend','w_hist','m_hist','w_close','m_close'):
        pd.testing.assert_series_equal(saved[key],raw[key].reindex(saved.index),check_names=False)
    for prefix in ('w','m'):
        for code,g in cycles.groupby('index_code',sort=True):
            periods=g.loc[g[prefix+'_available'].notna()].drop_duplicates(prefix+'_available').sort_values(prefix+'_available')
            step=periods[prefix+'_hist'].diff();lookup=dict(zip(periods[prefix+'_available'],step))
            previous=dict(zip(periods[prefix+'_available'],step.shift()))
            part=saved.loc[code]
            if not np.allclose(part[prefix+'_hist_step'],part[prefix+'_available'].map(lookup),equal_nan=True,rtol=0,atol=1e-12):
                raise ValueError('prelaunch completed-cycle change')
            if not np.allclose(part[prefix+'_hist_step_prev'],part[prefix+'_available'].map(previous),equal_nan=True,rtol=0,atol=1e-12):
                raise ValueError('prelaunch previous cycle change')
    dates=pd.DatetimeIndex(sorted(daily.trade_date.unique()));groups={c:g.set_index('trade_date').reindex(dates) for c,g in daily.groupby('index_code')}
    eligible=features.loc[features.ordinal.ge(120)]
    chosen=eligible.sample(min(samples,len(eligible)),random_state=7);count=0
    for x in chosen.itertuples():
        g=groups[x.index_code];i=int(x.ordinal);ret=g.daily_return.to_numpy(float)
        prices=100*np.cumprod(1+np.where(np.isfinite(ret),ret,0.))
        recent=prices[i-19:i+1];amount=g.amount.to_numpy(float);share=g.amount_share.to_numpy(float)
        expected_price=[prices[i],max(prices[i-20:i]),prices[i-1],max(prices[i-21:i-1]),
            (recent.max()-recent.min())/recent.mean(),
            np.sum(np.where(ret[i-9:i+1]>0,amount[i-9:i+1],0.))/np.sum(amount[i-9:i+1]),
            amount[i]/amount[i-20:i].mean(),share[i-4:i+1].mean()/share[i-19:i+1].mean()]
        observed=[x.price,x.prior_high20,x.previous_price,x.previous_high20,x.width20,x.up_amount10,x.amount_ratio20,x.share_ratio5_20]
        if not np.allclose(observed,expected_price,equal_nan=True,rtol=1e-10,atol=1e-11):
            raise ValueError('prelaunch price/participation windows')
        for n in (5,20,60,120):
            values=ret[i-n+1:i+1]
            expected=np.prod(1+values)-1 if np.isfinite(values).all() else np.nan
            if not np.isclose(getattr(x,f'return{n}'),expected,equal_nan=True,rtol=1e-10,atol=1e-11):
                raise ValueError('prelaunch return window')
        for n in (20,60):
            expected=np.std(ret[i-n+1:i+1],ddof=1)
            if not np.isclose(getattr(x,f'vol{n}'),expected,equal_nan=True,atol=1e-12):
                raise ValueError('prelaunch volatility')
        expected=[]
        for end in (i-10,i):
            window=g.iloc[end-9:end+1]
            valid=window.flow_coverage.ge(.8).all() and window.flow_count_coverage.ge(.8).all() and window.matched_amount.gt(0).all()
            net=(window.net_flow.sum()/window.matched_amount.sum() if valid and window.net_flow.notna().all() else np.nan)
            large=(window.large_flow.sum()/window.matched_amount.sum() if valid and window.large_flow.notna().all() else np.nan)
            expected.append((net,large))
        if not np.allclose([x.flow_change10,x.large_change10],np.subtract(expected[1],expected[0]),equal_nan=True,rtol=1e-10,atol=1e-12):
            raise ValueError('prelaunch flow window')
        expected=g.breadth20.iloc[i]-g.breadth20.iloc[i-5]
        if not np.isclose(x.breadth_change5,expected,equal_nan=True,atol=1e-12):
            raise ValueError('prelaunch breadth shift')
        count+=1
    return count


def validate_inference(events,intervals,calendar):
    for row in intervals.itertuples():
        _,lo,hi=next(x for x in PERIODS if x[0]==row.period);dates=calendar[(calendar.year>=lo)&(calendar.year<=hi)]
        part=events.loc[events.policy.eq(row.policy)&events['delta_'+row.metric].notna()]
        groups=part.groupby('trade_date')['delta_'+row.metric]
        means=groups.mean().reindex(dates);weights=groups.count().reindex(dates)
        valid=means.notna()&weights.gt(0);num=(means*weights).where(valid,0).to_numpy(float)
        den=weights.where(valid,0).to_numpy(float)
        if int(valid.sum())!=row.observed_dates:
            raise ValueError('prelaunch weighted dates')
        estimate=num.sum()/den.sum() if den.sum()>0 else np.nan
        if not np.isclose(estimate,row.estimate,equal_nan=True,atol=1e-12):
            raise ValueError('prelaunch weighted estimate')
        if valid.sum()<2:
            continue
        length=min(60,len(dates));rng=np.random.default_rng(7);draws=[]
        for _ in range(1000):
            starts=rng.integers(0,len(dates)-length+1,size=int(np.ceil(len(dates)/length)))
            indices=(starts[:,None]+np.arange(length)).ravel()[:len(dates)]
            if den[indices].sum()>0:
                draws.append(num[indices].sum()/den[indices].sum())
        draws=np.asarray(draws)
        expected=[*np.quantile(draws,[.025,.975]),(1+sum(abs(draws-estimate)>=abs(estimate)))/(1+len(draws))]
        if not np.allclose([row.lower,row.upper,row.p_centered],expected,rtol=0,atol=1e-12):
            raise ValueError('prelaunch weighted resampling')
    if len(intervals)!=54 or not np.allclose(intervals.holm_p,holm_adjust(intervals.p_centered),equal_nan=True,rtol=0,atol=1e-12):
        raise ValueError('prelaunch Holm54')
    return len(intervals)


def review():
    if (OUTPUT/'manifest.json').exists():
        print('[D53] immutable archive',verify_archive(OUTPUT));return
    registry=read_json(OUTPUT/'registry.json')
    for path,digest in dict(registry['sources'],**registry['code']).items():
        if r._sha256(Path(path))!=digest:
            raise ValueError('D53 source drift '+path)
    if registry['spec']!=r._sha256(OUTPUT/'SPEC.md') or registry['breadth_sha256']!=r._sha256(OUTPUT/'breadth_inputs.parquet'):
        raise ValueError('D53 spec/breadth drift')
    verify_archive(D52)
    data=pd.read_parquet(D52/'daily_inputs.parquet').merge(pd.read_parquet(OUTPUT/'breadth_inputs.parquet'),on=['index_code','trade_date'],validate='one_to_one')
    features=pd.read_parquet(OUTPUT/'features.parquet');labels=pd.read_parquet(OUTPUT/'future_labels.parquet')
    events=pd.read_parquet(OUTPUT/'events.parquet')
    samples=validate_feature_samples(data,pd.read_parquet(D52/'sector_features.parquet'),features)
    event_count=validate_events(features,events);label_count=validate_labels(data,labels)
    print('[D53 review] events and all future paths passed',event_count,label_count,flush=True)
    keys=['index_code','trade_date'];lookup=labels.set_index(keys)
    for metric in METRICS:
        expected=lookup[metric].reindex(pd.MultiIndex.from_frame(events[keys])).to_numpy(float)
        if not np.allclose(events['future_'+metric],expected,equal_nan=True,rtol=0,atol=1e-12):
            raise ValueError('D53 event label join')
    for policy in POLICIES:
        controls=features.loc[features['eligible_'+policy]&~features[policy],keys].merge(labels,on=keys,validate='one_to_one')
        e=events.loc[events.policy.eq(policy)]
        for metric in METRICS:
            grouped=controls.groupby('trade_date')[metric];count=e.trade_date.map(grouped.count()).fillna(0)
            mean=e.trade_date.map(grouped.mean()).where(count.ge(3))
            delta=e['future_'+metric]-mean
            if not np.allclose(e['control_n_'+metric],count) or not np.allclose(e['control_'+metric],mean,equal_nan=True,rtol=0,atol=1e-12) or not np.allclose(e['delta_'+metric],delta,equal_nan=True,rtol=0,atol=1e-12):
                raise ValueError('D53 matched same-day controls')
    summary=pd.read_csv(OUTPUT/'summary.csv',float_precision='round_trip')
    for row in summary.itertuples():
        _,lo,hi=next(x for x in PERIODS if x[0]==row.period)
        g=events.loc[events.policy.eq(row.policy)&events.trade_date.dt.year.between(lo,hi)]
        if row.events!=len(g) or row.mature60!=g.future_launch60.notna().sum() or not np.isclose(row.success60,g.future_launch60.mean(),equal_nan=True):
            raise ValueError('D53 event summary')
        for n in (20,60):
            if not np.isclose(getattr(row,f'mean_return{n}'),g[f'future_return{n}'].mean(),equal_nan=True,atol=1e-12):
                raise ValueError('D53 raw mean')
        for metric in METRICS:
            if not np.isclose(getattr(row,'delta_'+metric),g['delta_'+metric].mean(),equal_nan=True,atol=1e-12):
                raise ValueError('D53 contrast mean')
    count=validate_inference(events,pd.read_csv(OUTPUT/'intervals.csv',float_precision='round_trip'),pd.DatetimeIndex(sorted(data.trade_date.unique())))
    gates=read_json(OUTPUT/'observation_gates.json')
    for policy in POLICIES:
        part=summary.loc[summary.policy.eq(policy)];recent=events.loc[events.policy.eq(policy)&events.trade_date.dt.year.ge(2021)]
        expected=dict(each_period_30=bool(part.paired60.ge(30).all()),recent_100=bool(recent.delta_launch60.notna().sum()>=100),
            excess_not_negative=bool(part.delta_excess60.ge(0).all()),success_not_negative=bool(part.delta_launch60.ge(0).all()),
            recent_return20_positive=bool(recent.future_return20.mean()>0),recent_return60_positive=bool(recent.future_return60.mean()>0))
        if gates[policy]['checks']!=expected or gates[policy]['observation_candidate']!=all(expected.values()) or gates[policy]['formal_upgrade']:
            raise ValueError('D53 observation gate')
    r._write_json(OUTPUT/'independent_review.json',dict(status='passed',features=len(features),primitive_samples=samples,
        event_count=event_count,all_label_rows=label_count,comparisons=count,review_sha256=r._sha256(Path(__file__)),
        boundary='all signal/cooldown/control/label rows; primitive rolling fields sampled512; no fresh OOS'))
    print('[D53] independent review passed',event_count,label_count,count,flush=True)


def seal():
    if (OUTPUT/'manifest.json').exists():
        print('[D53] immutable archive',verify_archive(OUTPUT));return
    reviewed=read_json(OUTPUT/'independent_review.json')
    if reviewed['status']!='passed' or reviewed['review_sha256']!=r._sha256(Path(__file__)) or reviewed['comparisons']!=54:
        raise ValueError('D53 review incomplete')
    suites=list(ET.parse(OUTPUT/'regression.xml').getroot().iter('testsuite'))
    if not suites or any(int(x.get('failures',0))+int(x.get('errors',0)) for x in suites):
        raise ValueError('D53 regression failed')
    report=Path('docs/quant/strategies/strategy-01-double5-cash-value-breadth/sector-prelaunch-findings-2026-10-19.md')
    if not report.exists() or not (OUTPUT/'README.md').exists():
        raise ValueError('D53 report missing')
    registry=read_json(OUTPUT/'registry.json')
    sources=dict(registry['sources'])
    for path in (report,Path('tests/quant/research/test_sector_prelaunch.py')):
        sources[str(path)]=r._sha256(path)
    outputs={};invalid={}
    for path in OUTPUT.rglob('*'):
        if path.is_file() and path!=OUTPUT/'manifest.json':
            key=path.relative_to(OUTPUT).as_posix()
            (invalid if key.startswith('invalid_attempts/') else outputs)[key]=r._sha256(path)
    r._write_json(OUTPUT/'manifest.json',dict(status='completed_exploratory_no_upgrade',formal_strategy='unchanged D23/v3',
        code_hashes=dict(registry['code'],**{str(Path(__file__)):r._sha256(Path(__file__))}),source_hashes=sources,
        output_hashes=outputs,invalid_attempt_hashes=invalid,invalid_attempts_are_performance_evidence=False,
        regression_tests=sum(int(x.get('tests',0)) for x in suites),account_replays=0))
    print('[D53] sealed',verify_archive(OUTPUT),flush=True)


if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('--seal',action='store_true')
    seal() if parser.parse_args().seal else review()
