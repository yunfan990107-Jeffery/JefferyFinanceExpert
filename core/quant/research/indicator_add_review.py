"""D51 independent indicator history, one-add state-machine and cash review."""
from pathlib import Path
import argparse
import xml.etree.ElementTree as ET
import numpy as np
import pandas as pd
from core.quant.research.scaling_catalog_review import validate_ledger,validate_actions,independent_period,opening_diagnostics
from core.quant.research.execution_budget_review import verify_archive,validate_intervals
from core.quant.research import strategy_one_d33_rank as r
from core.quant.engine.costs import CostModel


def read_audit_csv(path,columns=()):
    """Preserve serialized IEEE floats when comparing CSV journals to Parquet."""
    try:
        return pd.read_csv(path,float_precision='round_trip')
    except pd.errors.EmptyDataError:
        return pd.DataFrame(columns=columns)


def validate_features(history,quotes):
    """Regenerate technical quantities from saved 2015+ primitive history."""
    history=history.copy();quotes=quotes.copy()
    for frame in (history,quotes):
        frame.trade_date=frame.trade_date.map(str)
    if history.duplicated(['ts_code','trade_date']).any() or quotes.duplicated(['ts_code','trade_date']).any():
        raise ValueError('duplicate feature input')
    groups={c:g.sort_values('trade_date').set_index('trade_date') for c,g in quotes.groupby('ts_code')}
    checked=0
    for code,g in history.sort_values(['ts_code','trade_date']).groupby('ts_code'):
        if code not in groups:
            continue
        g=g.reset_index(drop=True)
        c=g.continuous_close.astype(float);v=g.volume_shares.astype(float)
        short,long=c.rolling(5).mean(),c.rolling(20).mean()
        difference=c.ewm(span=12,adjust=False).mean()-c.ewm(span=26,adjust=False).mean()
        oscillator=difference-difference.ewm(span=9,adjust=False).mean()
        expected=pd.DataFrame(dict(ind_prior10=c.shift().rolling(10).max(),ind_prior20=c.shift().rolling(20).max(),
            ind_prior_volume5=v.shift().rolling(5).mean()))
        expected['ind_ma']=(short>long)&(short.shift()<=long.shift())
        expected['ind_macd']=(oscillator>0)&(oscillator.shift()<=0)
        large=(v>=expected.ind_prior_volume5*1.5)&(expected.ind_prior_volume5>0)
        expected['ind_ma_volume']=expected.ind_ma&large
        expected['ind_macd_volume']=expected.ind_macd&large
        expected['ind_breakout10']=c>expected.ind_prior10
        expected['ind_breakout20']=c>expected.ind_prior20
        expected['ind_volume20']=expected.ind_breakout20&large
        expected.loc[:118,[x for x in expected if x not in ('ind_prior10','ind_prior20','ind_prior_volume5')]]=False
        expected.index=g.trade_date
        saved=groups[code]
        target=expected.loc[saved.index]
        for key in target:
            if target[key].dtype==bool:
                valid=np.array_equal(saved[key].to_numpy(bool),target[key].to_numpy(bool))
            else:
                valid=np.allclose(saved[key],target[key],rtol=1e-12,atol=1e-8,equal_nan=True)
            if not valid:
                raise ValueError('independent feature mismatch: '+str(code)+' '+key)
        if 'ma5' in saved:
            for key,value in [('ma5',short),('ma20',long)]:
                indexed=pd.Series(value.to_numpy(),index=g.trade_date)
                if not np.allclose(saved[key],indexed.loc[saved.index],rtol=1e-12,atol=1e-8,equal_nan=True):
                    raise ValueError('feature warmed moving average')
        checked+=len(saved)
    if checked!=len(quotes):
        raise ValueError('feature symbol coverage')
    return checked


def validate_indicator_actions(samples,requests,confirmations,initial,orders,attempts,curve,quotes,costs,policy,strong):
    frames=[]
    for frame in (samples,requests,confirmations,initial,orders,attempts,curve,quotes):
        frame=frame.copy()
        for key in ('trade_date','entry_date','signal_date','target_date'):
            if key in frame:
                frame[key]=frame[key].map(str)
        frames.append(frame)
    samples,requests,confirmations,initial,orders,attempts,curve,quotes=frames
    # Reuse only the known initial sizing and all broker cash-journal checks.
    base=validate_actions(samples.iloc[:0],requests.iloc[:0],initial,orders,attempts,curve,quotes,costs,'half5',strong)
    price=quotes.set_index(['ts_code','trade_date']);capital=curve.set_index('trade_date')
    req={(x.ts_code,x.entry_date,x.trade_date):x for x in requests.itertuples()}
    conf={(x.ts_code,x.entry_date,x.trade_date):x for x in confirmations.itertuples()}
    if len(req)!=len(requests) or len(conf)!=len(confirmations) or requests.duplicated(['ts_code','entry_date']).any():
        raise ValueError('duplicate indicator add / confirmation')
    ordermap=orders.set_index('order_id')
    initial_by={str(k):v.to_dict('records') for k,v in initial.groupby('signal_date')}
    used=set();expected=set();observed_confirm=set();setups={}
    strong={str(x) for x in strong}
    names={'ma_cross':'ind_ma','macd_cross':'ind_macd','ma_volume':'ind_ma_volume','macd_volume':'ind_macd_volume',
        'breakout10':'ind_breakout10','breakout20':'ind_breakout20','volume20':'ind_volume20'}
    def reserve(q,close):
        if not q:
            return 0.
        p=costs.fill_price(r.OrderSide.BUY,float(close))
        return q*p*1.002+costs.costs(r.OrderSide.BUY,p,q).total
    for day,group in samples.groupby('trade_date',sort=True):
        prepaid=sum(reserve(int(x['quantity']),price.loc[(x['ts_code'],day),'close']) for x in initial_by.get(day,[]))
        cash=float(capital.loc[day,'cash'])-prepaid
        for x in group.sort_values('ts_code').itertuples():
            episode=(x.ts_code,x.entry_date);key=(*episode,day);bar=price.loc[(x.ts_code,day)]
            if not np.allclose([x.signal_nav,x.equity],
                    [capital.loc[x.signal_date,'equity'],capital.loc[day,'equity']],rtol=0,atol=1e-6):
                raise ValueError('indicator signal / current NAV anchor')
            trigger=False;setup=None
            if episode not in used and 1<=x.age<=19:
                if policy=='retest20':
                    setup=setups.get(episode)
                    if setup is not None and (int(bar.ordinal)-setup['ordinal']>5 or float(bar.continuous_close)<setup['level']):
                        setups.pop(episode);setup=None
                    if setup is None:
                        if bool(bar.ind_breakout20):
                            setups[episode]=dict(ordinal=int(bar.ordinal),level=float(bar.ind_prior20),volume=float(bar.volume_shares))
                    else:
                        trigger=(1<=int(bar.ordinal)-setup['ordinal']<=5
                            and float(bar.low)*float(bar.continuous_close)/float(bar.close)<=1.01*setup['level']
                            and float(bar.continuous_close)>=setup['level'] and float(bar.close)>=float(bar.open)
                            and float(bar.volume_shares)<setup['volume'] and float(bar.volume_shares)<=float(bar.ind_prior_volume5))
                else:
                    trigger=bool(bar[names[policy]])
            if trigger:
                if key not in conf:
                    raise ValueError('missing causal indicator confirmation')
                if policy=='retest20':
                    row=conf[key]
                    if not np.allclose([row.setup_ordinal,row.setup_level,row.setup_volume],
                            [setup['ordinal'],setup['level'],setup['volume']],rtol=0,atol=1e-8):
                        raise ValueError('fixed breakout setup anchor')
                observed_confirm.add(key)
            q=0;debit=0.
            valid=trigger and not x.exiting and day not in strong and not x.cohort_risk and bool(bar.is_entry_eligible)
            valid=valid and not bool(bar.is_st_approx) and bool(bar.is_tradable)
            valid=valid and float(bar.close)>x.average_cost and float(bar.continuous_close)>float(bar.ma5)
            if valid:
                remaining=min(.1*x.signal_nav-x.cost_amount,.15*x.signal_nav-x.cumulative_buy_cost)
                notional=min(.05*x.signal_nav,remaining,.1*x.equity-x.total_shares*float(bar.close))
                p=costs.fill_price(r.OrderSide.BUY,float(bar.close))
                q=int(max(notional,0.)/p/costs.lot_size)*costs.lot_size
                while q and reserve(q,float(bar.close))>min(max(cash,0.),remaining)+1e-9:
                    q-=costs.lot_size
                debit=reserve(q,float(bar.close))
            if q!=x.quantity:
                raise ValueError('indicator quantity / trigger / gates')
            if not np.allclose([x.initial_reserve,x.cash_available],[prepaid,max(cash,0.)],rtol=0,atol=1e-6):
                raise ValueError('indicator cash priority')
            if q:
                row=req.get(key)
                if row is None or row.quantity!=q or row.stage!='sig_'+policy or row.persistent:
                    raise ValueError('indicator request quantity')
                if day<curve.trade_date.max():
                    if row.order_id not in ordermap.index:
                        raise ValueError('indicator scheduled order')
                    o=ordermap.loc[row.order_id]
                    if o.quantity!=q or o.persistent or o.price_field!='open':
                        raise ValueError('indicator order fields')
                used.add(episode);expected.add(key);cash-=debit
    if observed_confirm!=set(conf) or expected!=set(req):
        raise ValueError('indicator trace coverage')
    return dict(requests=len(req),states=len(samples),confirmed_signals=len(conf),broker_and_initial=base)


def review():
    from core.quant.research.strategy_one_d51 import OUTPUT,D50,D49,POLICIES,MODES,account_path,read_json,verify_completed
    if (OUTPUT/'manifest.json').exists():
        print('[D51] immutable archive',verify_archive(OUTPUT));return
    registry=read_json(OUTPUT/'trial_registry.json')
    for family in ('code','sources','dependencies'):
        for path,digest in registry[family].items():
            if r._sha256(Path(path))!=digest:
                raise ValueError('D51 source drift: '+path)
    if r._sha256(OUTPUT/'SPEC.md')!=registry['spec'] or r._sha256(OUTPUT/'feature_input.parquet')!=registry['feature_input_sha256']:
        raise ValueError('D51 input identity')
    quotes=pd.read_parquet(OUTPUT/'audit_quotes.parquet')
    features=validate_features(pd.read_parquet(OUTPUT/'feature_input.parquet'),quotes)
    table=read_audit_csv(OUTPUT/'comparison.csv')
    if len(table)!=104 or set(table.candidate_id)!=set(registry['trials']):
        raise ValueError('D51 trial coverage')
    strong=set(read_json(OUTPUT/'strong_dates.json'));reports={};curves={};diagnostics=[]
    for name in registry['trials']:
        folder=OUTPUT/name
        if not verify_completed(folder,registry['identity']):
            raise ValueError('incomplete D51 account')
        path=account_path(name);reused=(folder/'source.json').exists()
        if reused:
            for file,digest in read_json(folder/'source.json')['files'].items():
                if r._sha256(path/file)!=digest:
                    raise ValueError('reused D51 reference changed')
        fills,orders,curve,trades,exp=[read_audit_csv(path/(k+'.csv')) for k in ('fills','orders','equity','trades','exposures')]
        check={'reused_proof':str(path)} if reused else {}
        if not reused:
            costs=CostModel.from_dict(read_json(path/'audit.json')['costs'])
            samples=pd.read_parquet(path/'samples.parquet')
            actions=read_audit_csv(path/'corporate_actions.csv',('ts_code','effective_date','cash_amount','stock_shares'))
            part=quotes.loc[quotes.ts_code.isin(set(orders.ts_code)|set(fills.ts_code))]
            requests=read_audit_csv(path/'requests.csv',('ts_code','entry_date','trade_date','order_id'))
            confirm=read_audit_csv(path/'confirmations.csv',('ts_code','entry_date','trade_date'))
            check['ledger']=validate_ledger(fills,actions,samples,curve,part,costs,trades)
            check['actions']=validate_indicator_actions(samples,requests,confirm,read_audit_csv(path/'initial_orders.csv'),orders,
                read_audit_csv(path/'attempts.csv'),curve,part,costs,name.split('_slip')[0],strong)
            diag=opening_diagnostics(samples,requests,fills,curve,part)
            if len(diag):
                diag.insert(0,'candidate_id',name);diagnostics.append(diag)
        for row in table.loc[table.candidate_id.eq(name)].itertuples():
            lo,hi={'background':(2016,2026),'full':(2021,2026),'2021-2024':(2021,2024),'2025-2026':(2025,2026)}[row.period]
            for key,value in independent_period(curve,lo,hi).items():
                if not np.isclose(value,getattr(row,key),rtol=0,atol=1e-10,equal_nan=True):
                    raise ValueError('D51 period metric '+key)
            selected=exp.loc[pd.to_datetime(exp.trade_date).dt.year.between(lo,hi)]
            if abs(selected.exposure.mean()-row.average_exposure)>1e-10:
                raise ValueError('D51 exposure metric')
        idx=np.flatnonzero(pd.to_datetime(curve.trade_date).dt.year.ge(2021))
        curves[name]=curve.iloc[idx[0]-1:].reset_index(drop=True)
        reports[name]=check
        print('[D51 review]',name,'reused' if reused else check['ledger'],flush=True)
    intervals=read_audit_csv(OUTPUT/'intervals.csv')
    if len(intervals)!=96:
        raise ValueError('D51 comparison family')
    count=validate_intervals(intervals,curves)
    index=table.set_index(['candidate_id','period']);gates=read_json(OUTPUT/'observation_gates.json')
    for mode in POLICIES:
        checks={};alpha={}
        for bp in (10,20):
            name=f'{mode}_slip{bp}';a=index.loc[(name,'full')];b=index.loc[(f'time_front_slip{bp}','full')]
            checks.update({f'{bp}_'+k:bool(v) for k,v in dict(cagr10=a.annualized_return>=.10,dd15=a.max_drawdown<=.15,
                calmar_not_worse=a.calmar>=b.calmar,tail_not_worse=a.expected_shortfall5>=b.expected_shortfall5,
                final_positive=index.loc[(name,'2025-2026'),'total_return']>0,enough_adds=a.actual_adds>=50).items()})
            contrast=intervals.loc[intervals.candidate_id.eq(name)&intervals.reference.eq(f'time_front_slip{bp}')&intervals.period.eq('full')].iloc[0]
            alpha[f'{bp}_exposure_within2pp']=bool(abs(a.average_exposure-b.average_exposure)<=.02)
            alpha[f'{bp}_statistical_support']=bool(contrast.lower>0 and contrast.holm_p<.05)
        if gates[mode]['checks']!=checks or gates[mode]['alpha_checks']!=alpha or gates[mode]['observation_candidate']!=all(checks.values()) or gates[mode]['alpha_supported']!=all(alpha.values()) or gates[mode]['formal_upgrade']:
            raise ValueError('D51 preregistered gates')
    if diagnostics:
        pd.concat(diagnostics,ignore_index=True).to_csv(OUTPUT/'opening_exposures.csv',index=False)
    r._write_json(OUTPUT/'independent_review.json',dict(status='passed',accounts=reports,feature_rows=features,
        independently_rebuilt_intervals=count,prior_proofs={'d50':verify_archive(D50),'d49':verify_archive(D49)},
        review_code_sha256=r._sha256(Path(__file__)),
        limitations=['historical research, not new OOS','different actual exposure and opportunity paths',
            'reused references rely on unchanged prior sealed account proofs','cohort risk flag inherited from frozen execution snapshots']))


def seal():
    from core.quant.research.strategy_one_d51 import OUTPUT,read_json,account_path
    if (OUTPUT/'manifest.json').exists():
        print('[D51] immutable archive',verify_archive(OUTPUT));return
    registry=read_json(OUTPUT/'trial_registry.json');reviewed=read_json(OUTPUT/'independent_review.json')
    if reviewed['status']!='passed' or len(reviewed['accounts'])!=26 or reviewed['independently_rebuilt_intervals']!=96:
        raise ValueError('D51 review incomplete')
    if r._sha256(Path(__file__))!=reviewed['review_code_sha256']:
        raise ValueError('D51 review changed')
    suites=list(ET.parse(OUTPUT/'regression.xml').getroot().iter('testsuite'))
    if not suites or any(int(x.get('failures',0))+int(x.get('errors',0)) for x in suites):
        raise ValueError('D51 regression failed')
    report=Path('docs/quant/strategies/strategy-01-double5-cash-value-breadth/indicator-add-findings-2026-10-18.md')
    if not report.exists() or not (OUTPUT/'README.md').exists():
        raise ValueError('D51 report missing')
    sources=dict(registry['sources'],**registry['dependencies'])
    for file in [report,Path('tests/quant/research/test_indicator_add.py'),Path('core/quant/research/scaling_catalog.py'),
            Path('core/quant/research/scaling_catalog_review.py'),Path('core/quant/research/exposure_matched_add.py'),
            Path('core/quant/research/execution_budget_review.py')]:
        sources[str(file)]=r._sha256(file)
    for name in registry['trials']:
        if (OUTPUT/name/'source.json').exists():
            for file in account_path(name).iterdir():
                if file.is_file():
                    sources[str(file)]=r._sha256(file)
    code=dict(registry['code']);code[str(Path(__file__))]=r._sha256(Path(__file__))
    r._write_json(OUTPUT/'manifest.json',dict(status='completed_research_not_promoted',formal_strategy='unchanged D23/v3',
        identity=registry['identity'],new_accounts=16,reused_accounts=10,
        output_hashes={p.relative_to(OUTPUT).as_posix():r._sha256(p) for p in OUTPUT.rglob('*') if p.is_file() and p.name!='manifest.json'},
        source_hashes=sources,code_hashes=code,regression_tests=sum(int(x.get('tests',0)) for x in suites)))
    print('[D51] sealed',verify_archive(OUTPUT),flush=True)


if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('--seal',action='store_true')
    seal() if parser.parse_args().seal else review()
