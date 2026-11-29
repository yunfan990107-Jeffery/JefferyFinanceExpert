"""Paired economics, multiplicity, and independent saved-ledger arithmetic."""
from dataclasses import replace

import numpy as np
import pandas as pd

from core.quant.contracts import OrderSide
from core.quant.engine.costs import CostModel
from core.quant.research.calendar_statistics import calendar_bootstrap, holm_adjust
from core.strategy_exit_research.study import OUT
from core.strategy_resonance.inputs import SNAPSHOT, read_json, verify_ids
from core.strategy_two.inputs import _write_json, sha256_file

PRIMARY=('cost5','break5','industry5','giveback25','atr25','extend25')
CONTROLS={'industry5':'industry_depth5','break5':'break_depth5','extend25':'extend_pnl25'}


def pair_paths(paths, mode, reference='baseline'):
    a=paths.loc[paths.scenario.eq(mode)].copy()
    b=paths.loc[paths.scenario.eq(reference)].copy()
    joined=a.merge(b,on='episode_id',suffixes=('','_base'),validate='one_to_one')
    paired=joined.loc[joined.status.eq('complete')&joined.status_base.eq('complete')].copy()
    paired['delta']=paired.economic_return_pct-paired.economic_return_pct_base
    return paired


def run():
    output=OUT/'analysis-v1'
    if output.exists():
        raise FileExistsError('fresh analysis output required')
    ids={}; frames={}; ledgers={}
    for name in ('core-v1','sector-v1','context-v1'):
        folder=OUT/name;m=read_json(folder/'manifest.json')
        assert m['status']=='complete'
        verify_ids(m['source_hashes']);ids.update(m['source_hashes'])
        for p,h in m['artifacts'].items():
            ids[str(folder/p)]=h
        ids[str(folder/'manifest.json')]=sha256_file(folder/'manifest.json')
        if name=='context-v1':continue
        for bp in (10,20):
            path=folder/(f'slip{bp}/paths.parquet' if name=='core-v1' else f'paths-slip{bp}.parquet')
            frames[name,bp]=pd.read_parquet(path)
            for kind in ('fills','actions'):
                path=folder/(f'slip{bp}/{kind}.parquet' if name=='core-v1' else f'{kind}-slip{bp}.parquet')
                f=pd.read_parquet(path)
                ledgers[name,bp,kind]={k:g for k,g in f.groupby(['episode_id','scenario'])} if len(f) else {}
    verify_ids(ids)
    ids[str(__file__)]=sha256_file(__file__)
    output.mkdir()
    calendar=pd.to_datetime(read_json(SNAPSHOT/'context.json')['calendar'])
    codes=sorted(set(frames['core-v1',10].ts_code)|set(frames['core-v1',20].ts_code))
    raw=pd.read_parquet(SNAPSHOT/'bars.parquet',columns=['ts_code','trade_date','open'],filters=[('ts_code','in',codes)])
    opens={(r.ts_code,pd.Timestamp(r.trade_date).date()):float(r.open) for r in raw.itertuples()}
    checked=fills_checked=0
    for (name,bp), paths in frames.items():
        costs=replace(CostModel.load_defaults(),slippage_rate=bp/10000)
        for row in paths.itertuples():
            origin='core-v1' if row.reused_baseline else name
            scenario='baseline' if row.reused_baseline else row.scenario
            key=row.episode_id,scenario
            f=ledgers[origin,bp,'fills'][key]
            a=ledgers[origin,bp,'actions'].get(key)
            cash=debit=0.; shares=0
            for fill in f.itertuples():
                day=pd.Timestamp(fill.trade_date).date();side=OrderSide(fill.side)
                assert day>pd.Timestamp(row.signal_date).date()
                price=costs.fill_price(side,opens[fill.ts_code,day])
                fee=costs.costs(side,price,fill.quantity)
                assert abs(price-fill.price)<1e-7
                assert all(abs(getattr(fee,c)-getattr(fill,c))<1e-7 for c in ('commission','stamp_duty','transfer_fee'))
                buy=side==OrderSide.BUY
                cash+=(price*fill.quantity if not buy else -price*fill.quantity)-fee.total
                shares+=fill.quantity if buy else -fill.quantity
                if buy:
                    assert fill.quantity%100==0
                    debit+=price*fill.quantity+fee.total
                fills_checked+=1
            if a is not None:
                cash+=a.cash_amount.sum();shares+=a.stock_shares.sum()
            assert abs(debit-row.buy_debit)<1e-6
            if row.status=='complete':
                assert shares==0
                assert abs(round(cash,2)-row.economic_net_pnl)<1e-7
                assert abs(cash/debit*100-row.economic_return_pct)<1e-7
            checked+=1
    summaries=[]; comparisons=[]; annual=[]; losses=[]; strata=[]
    market=pd.read_parquet(OUT/'context-v1/market.parquet').sort_values('trade_date')
    market.trade_date=pd.to_datetime(market.trade_date).dt.date
    change=dict(zip(market.trade_date,market.breadth60.diff(5)))
    for bp in (10,20):
        paths=pd.concat([frames['core-v1',bp],frames['sector-v1',bp]],ignore_index=True)
        for mode in paths.scenario.unique():
            p=pair_paths(paths,mode)
            ret=p.economic_return_pct
            changed=p.intervention.notna()&~p.intervention.eq('below_lot')
            summaries.append(dict(bp=bp,mode=mode,paired=len(p),censored_or_unpaired=len(paths.loc[paths.scenario.eq(mode)])-len(p),
                interventions=int(changed.sum()),trigger_dates=p.loc[changed,'intervention_day'].nunique(),
                win_pct=100*ret.gt(0).mean(),mean_pct=ret.mean(),delta_pp=p.delta.mean(),
                changed_delta_pp=p.loc[changed,'delta'].mean(),improved=int(p.delta.gt(1e-7).sum()),
                worsened=int(p.delta.lt(-1e-7).sum()),loss_to_win=int((ret.gt(0)&p.economic_return_pct_base.le(0)).sum()),
                win_to_loss=int((ret.le(0)&p.economic_return_pct_base.gt(0)).sum()),
                saved_currency=p.loc[p.delta.gt(0),'economic_net_pnl'].sum()-p.loc[p.delta.gt(0),'economic_net_pnl_base'].sum(),
                hurt_currency=p.loc[p.delta.lt(0),'economic_net_pnl_base'].sum()-p.loc[p.delta.lt(0),'economic_net_pnl'].sum()))
            p.to_parquet(output/f'pairs-{mode}-{bp}.parquet',index=False)
            for year,g in p.groupby(pd.to_datetime(p.signal_date).dt.year):
                annual.append(dict(bp=bp,mode=mode,year=int(year),n=len(g),mean_delta_pp=g.delta.mean()))
            if mode in PRIMARY:
                for reference in ('baseline',*([CONTROLS[mode]] if mode in CONTROLS else [])):
                    pair=pair_paths(paths,mode,reference)
                    daily=pair.groupby(pd.to_datetime(pair.signal_date)).delta.agg(['mean','size'])
                    stat=calendar_bootstrap(daily['mean'],calendar,weights=daily['size'],samples=5000,seed=20261107,block_length=60)
                    comparisons.append(dict(bp=bp,mode=mode,reference=reference,**stat))
            if mode!='baseline':
                losses.extend(p.nsmallest(3,'delta')[['episode_id','ts_code','signal_date','delta','economic_return_pct','economic_return_pct_base']].assign(bp=bp,mode=mode).to_dict('records'))
        states=pd.read_parquet(OUT/f'sector-v1/states-slip{bp}.parquet')
        active=states.loc[~states.hard_exit].copy()
        full=active.groupby(['signal_date','trade_date']).gain.agg(['size',lambda v:v.le(0).mean()]).reset_index()
        full.columns=['signal_date','trade_date','batch_n_fixed','underwater_fixed']
        state5=states.loc[states.age.eq(5)].merge(full,on=['signal_date','trade_date'],how='left',validate='many_to_one')
        state5.trade_date=pd.to_datetime(state5.trade_date).dt.date
        state5['change_fixed']=state5.trade_date.map(change)
        state5['batch_fixed']=np.where(state5.batch_n_fixed.ge(3)&state5.change_fixed.notna(),
            np.where(state5.underwater_fixed.ge(2/3)&state5.change_fixed.lt(0),'systemic','other'),'unknown')
        state5.to_parquet(output/f'landmarks-{bp}.parquet',index=False)
        for mode in ('cost5','industry5','break5'):
            pair=pair_paths(paths,mode).merge(state5[['episode_id','volume_state','batch_fixed']],on='episode_id',how='left',validate='one_to_one')
            pair=pair.loc[pair.intervention.eq('early')]
            for field in ('volume_state','batch_fixed'):
                for label,g in pair.groupby(field,dropna=False):
                    strata.append(dict(bp=bp,mode=mode,dimension=field,group=str(label),n=len(g),mean_delta_pp=g.delta.mean(),
                        saved=int(g.delta.gt(0).sum()),hurt=int(g.delta.lt(0).sum())))
    assert len(comparisons)==18
    comp=pd.DataFrame(comparisons)
    comp['holm18']=holm_adjust(comp.p_centered.fillna(1).tolist())
    summary=pd.DataFrame(summaries);summary.to_csv(output/'summary.csv',index=False)
    comp.to_csv(output/'comparisons.csv',index=False)
    yearly=pd.DataFrame(annual);yearly.to_csv(output/'annual.csv',index=False)
    pd.DataFrame(losses).to_csv(output/'hurt-cases.csv',index=False)
    pd.DataFrame(strata).to_csv(output/'strata.csv',index=False)
    gates={}
    for mode in PRIMARY:
        gate={}
        for bp in (10,20):
            s=summary.loc[summary.bp.eq(bp)&summary['mode'].eq(mode)].iloc[0]
            p=pd.read_parquet(output/f'pairs-{mode}-{bp}.parquet')
            cs=comp.loc[comp.bp.eq(bp)&comp['mode'].eq(mode)]
            gate[f'{bp}_support']=bool(s.interventions>=30 and s.trigger_dates>=20)
            gate[f'{bp}_positive']=bool(s.delta_pp>0)
            gate[f'{bp}_corrected']=bool(cs['lower'].gt(0).all()&cs.holm18.lt(.05).all()&cs.status.eq('ok').all())
            gate[f'{bp}_both_periods']=all(p.loc[pd.to_datetime(p.signal_date).dt.year.between(lo,hi),'delta'].mean()>0 for lo,hi in ((2016,2020),(2021,2026)))
            gate[f'{bp}_without_top_delta']=bool(p.delta.drop(p.delta.idxmax()).mean()>0)
        gates[mode]=dict(account_candidate=all(gate.values()),checks=gate)
    _write_json(output/'gates.json',gates)
    verify_ids(ids)
    _write_json(output/'manifest.json',dict(status='complete',source_hashes=ids,
        arithmetic_paths_checked=checked,fills_checked=fills_checked,production_changed=False,
        limitations='Independent saved price/fee/share/cash arithmetic; decision logic covered by tests, not a second full execution implementation.',
        account_candidates=[k for k,g in gates.items() if g['account_candidate']],
        artifacts={p.name:sha256_file(p) for p in output.iterdir() if p.is_file() and p.name!='manifest.json'}))
    print(summary.to_string(index=False),flush=True)
    print('D57 account candidates',[k for k,g in gates.items() if g['account_candidate']],flush=True)


if __name__ == '__main__':
    run()
