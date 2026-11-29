"""D56 second-round input repair only. Same two strategies and diagnostics.

Remove label-derived cross-section/purges from cash/value ranking. Never
rewrite legacy caches, raw DB, parameters or production strategy functions.
"""
from __future__ import annotations

from dataclasses import replace
from datetime import date
import hashlib
import json
import os
from pathlib import Path

import duckdb
import numpy as np
import pandas as pd

from core.quant.research import strategy_one_d33_rank as r
from core.quant.research import strategy_one_final_validation as parent
from core.quant.research import strategy_one_d49 as d49
from core.quant.research.strategy_one_forward import build_forward_cash_panels
from core.quant.research.cash_value_transfer_study import build_cash_value_events
from core.quant.research.strategy_one_d47_audit import independent_market_gate
from core.quant.research.strategy_one_d31_rules import build_technical_state
from core.quant.research.strategy_one_d21 import build_rank_state,apply_ranking_variant,_d21_warmup_start
from core.quant.research.strategy_one_d23 import strategy_for_d23_variant
from core.quant.research.strategy_one_d19 import _prepare_candidates,apply_market_variant
from core.quant.research.exposure_matched_add import annual_weights
from core.quant.data.repository import QuantRepository
from core.quant.engine.corporate_actions import CorporateActionBook
from core.quant.research.execution_budget import BudgetAuditEngine
from core.quant.research.scaling_catalog import ScalingEngine

ROOT=Path('research/backtests/2026-10-19-d56-final-validation')
OUTPUT=ROOT/'round2-label-free'


def cash_events(hits):
    return pd.DataFrame(dict(signal_id='double5',ts_code=hits.ts_code,
        signal_date=pd.to_datetime(hits.trade_date),slot_return=0.,period='input_only'))


def replace_cash(hits,scored):
    scores=scored[['ts_code','signal_date','factor_score','factor_hit']].rename(
        columns={'signal_date':'trade_date','factor_hit':'cash_hit'}).copy()
    scores.trade_date=pd.to_datetime(scores.trade_date).dt.date
    fixed=hits.drop(columns=['factor_score','cash_hit'],errors='ignore').copy()
    fixed.trade_date=pd.to_datetime(fixed.trade_date).dt.date
    return fixed.merge(scores,on=['ts_code','trade_date'],how='left',validate='one_to_one')


def prepared_inputs(settings,identity):
    legacy=parent.read_json('research/backtests/2026-09-30-strategy-one-tail-repair/replay/manifest.json')
    cache=Path(legacy['inputs']['candidate_cache'])
    if r._sha256(cache)!=legacy['inputs']['candidate_cache_sha256']: raise ValueError('legacy raw signal cache drift')
    repo=QuantRepository(settings.db_path,read_only=True)
    try:
        codes=set(repo.mainboard_security_codes())
        rawpath=Path(os.path.relpath(cache,Path.cwd())).as_posix()
        pieces=[];changes=[]
        for year in range(2016,2027):
            folder=OUTPUT/'input_years'/str(year)
            done=folder/'complete.json';target=folder/'candidates.parquet'
            if done.exists():
                proof=parent.read_json(done)
                if proof['identity']!=identity or any(r._sha256(folder/k)!=v for k,v in proof['hashes'].items()):
                    raise ValueError('repaired input year drift')
                fixed=pd.read_parquet(target)
                changes.extend(parent.read_json(folder/'changes.json'))
                pieces.append(fixed);print('[D56 repair] reuse input year',year,flush=True);continue
            if folder.exists() and any(folder.iterdir()): raise ValueError('preserve incomplete input year: '+str(year))
            folder.mkdir(parents=True,exist_ok=True)
            lo=date(year,1,1);hi=min(date(year,12,31),date(2026,8,27))
            print('[D56 repair] label-free eligible cross-section',year,flush=True)
            build_forward_cash_panels(repo,lo,hi,folder/'cash_panels')
            raw=repo.connection.execute('SELECT * FROM read_parquet(?) WHERE raw_hit AND year(trade_date)=?',
                                       [rawpath,year]).df()
            raw=raw.loc[raw.ts_code.isin(codes)].copy()
            raw.trade_date=pd.to_datetime(raw.trade_date).dt.date
            scored=build_cash_value_events(settings.db_path,folder/'cash_panels',cash_events(raw))
            fixed=replace_cash(raw,scored)
            original=raw[['ts_code','trade_date','factor_score','cash_hit']].merge(
                fixed[['ts_code','trade_date','factor_score','cash_hit']],on=['ts_code','trade_date'],suffixes=('_old','_new'))
            original['score_changed']=~np.isclose(original.factor_score_old,original.factor_score_new,equal_nan=True,rtol=0,atol=1e-12)
            original['hit_changed']=original.cash_hit_old.fillna(False).astype(bool)!=original.cash_hit_new.fillna(False).astype(bool)
            daily=original.groupby('trade_date').agg(raw_hits=('ts_code','size'),old_scored=('factor_score_old','count'),
                new_scored=('factor_score_new','count'),score_changed=('score_changed','sum'),hit_changed=('hit_changed','sum')).reset_index()
            change=daily.assign(trade_date=daily.trade_date.map(str)).to_dict('records')
            changes.extend(change)
            fixed.to_parquet(target,index=False)
            r._write_json(folder/'changes.json',change)
            r._write_json(done,dict(identity=identity,hashes={p.relative_to(folder).as_posix():r._sha256(p)
                for p in folder.rglob('*') if p.is_file() and p!=done}))
            pieces.append(fixed)
        candidates=pd.concat(pieces,ignore_index=True)
        candidates.to_parquet(OUTPUT/'repaired_raw_candidates.parquet',index=False)
        pd.DataFrame(changes).to_csv(OUTPUT/'input_changes_daily.csv',index=False)
        market=repo.load_market_states(date(2016,1,4),date(2026,8,27),'market.v1')
        gated=apply_market_variant(_prepare_candidates(candidates,market),'union_low_mid_5slot')
        gated=gated.loc[gated.entry_hit].copy()
        spec=strategy_for_d23_variant('recent_cohort_any_loss_cap5')
        selected=sorted(gated.ts_code.unique())
        print('[D56 repair] preparing unchanged strategy state',len(selected),'symbols',flush=True)
        history=repo.load_standard_bars(date(2015,1,1),date(2026,8,27),selected)
        warmup=_d21_warmup_start(repo,spec,date(2016,1,4))
        ranked=apply_ranking_variant(gated,build_rank_state(history.loc[history.trade_date.ge(warmup)],gated[['ts_code','trade_date']]),'ma_depth_20')
        state=build_technical_state(history)
        bars=history.loc[history.trade_date.ge(date(2016,1,4))].merge(state,on=['ts_code','trade_date'],how='left',validate='one_to_one')
        bars['ind_ma']=bars.ma_cross
        dates=repo.load_trade_dates(date(2016,1,4),date(2026,8,27))
        if sorted(bars.trade_date.unique())!=dates: raise ValueError('corrected strategy omits calendar dates')
        classified=independent_market_gate(market)
        strong=set(classified.loc[classified.strong_only_day,'trade_date'])
        actions=CorporateActionBook(repo.load_corporate_actions(date(2016,1,4),date(2026,8,27)))
        metadata=dict(database_version=repo.data_version(),raw_cache_sha256=r._sha256(cache),
            repaired_candidates_sha256=r._sha256(OUTPUT/'repaired_raw_candidates.parquet'),
            fixed_strategy_parameters=True,eligible_panel_uses_outcomes=False,
            candidate_days=len(ranked),candidate_symbols=len(selected))
    finally:
        repo.close()
    return [spec,bars,ranked,None,strong,actions,parent.load_benchmark(),dates,metadata]


def run():
    OUTPUT.mkdir(parents=True,exist_ok=True)
    inputs=[Path(__file__),ROOT/'SPEC.md',ROOT/'ROUND2_INPUT_REPAIR.md',ROOT/'run_identity.json']
    dependencies=parent.read_json('research/backtests/2026-10-18-d51-indicator-add/trial_registry.json')['dependencies']
    code={str(p):r._sha256(p) for p in inputs}
    source=dict(code_hashes=code,dependencies=dependencies,
        versions=['D23','MA5_20'],diagnostic_accounts=list(parent.NEW_ACCOUNTS),
        round=2,reason='label-dependent universe/purge correction only')
    identity=hashlib.sha256(json.dumps(source,sort_keys=True).encode()).hexdigest()
    registry=OUTPUT/'run_identity.json'
    if registry.exists() and parent.read_json(registry)['identity']!=identity:
        raise ValueError('repair identity drift; preserve existing attempt')
    if not registry.exists(): r._write_json(registry,dict(identity=identity,**source))
    for name,digest in dependencies.items():
        if r._sha256(Path(name))!=digest: raise ValueError('frozen strategy dependency changed: '+name)
    prepared=prepared_inputs(r.QuantSettings.from_env(),identity)
    r._write_json(OUTPUT/'data_identity.json',prepared[-1])
    parent.OUTPUT=OUTPUT
    parent.REFERENCES={f'{v}_slip{bp}':OUTPUT/f'{v}_slip{bp}' for v in ('D23','MA5_20') for bp in (10,20)}
    for version in ('D23','MA5_20'):
        for bp in (10,20):
            name=f'{version}_slip{bp}';folder=OUTPUT/name
            from core.quant.research.strategy_one_d44 import verify_completed
            if verify_completed(folder,identity): continue
            if folder.exists() and any(folder.iterdir()): raise ValueError('preserve incomplete account: '+name)
            folder.mkdir(exist_ok=True)
            costs=replace(r.CostModel.load_defaults(),slippage_rate=bp/10000)
            if version=='D23':
                provider,_=parent.original_provider(prepared,'baseline',costs)
                engine=BudgetAuditEngine(prepared[1],1e6,costs,valuation_field='close',corporate_actions=prepared[5],cancelled=set())
            else:
                provider,_=parent.ma_provider(prepared,'ma_cross',costs)
                engine=ScalingEngine(prepared[1],1e6,costs,valuation_field='close',corporate_actions=prepared[5],cancelled=set(),observer=provider)
            r._reset_order_counter();print('[D56 repair] fixed account',name,flush=True)
            result=engine.run(provider)
            parent._save_result(folder,result,provider,engine,costs,identity)
            if version=='MA5_20':
                pd.DataFrame(provider.samples).to_parquet(folder/'states.parquet',index=False)
            r._write_json(OUTPUT/'run_status.json',dict(status='running',last_completed=name))
    training=[];d49.OUTPUT=OUTPUT
    for bp in (10,20):
        table=annual_weights(parent.read_csv(OUTPUT/f'MA5_20_slip{bp}/exposures.csv'),
                             parent.read_csv(OUTPUT/f'D23_slip{bp}/exposures.csv'),range(2021,2027))
        table['slippage_bp']=bp;training.append(table)
        weights={'match_ma_cross':dict(zip(table.year.astype(int),table.weight.astype(float)))}
        d49.run_account('match_ma_cross',bp,prepared,weights,identity)
    pd.concat(training,ignore_index=True).to_csv(OUTPUT/'annual_weights.csv',index=False)
    for version in ('D23','MA5_20'): parent.run_omission(version,prepared,identity)
    parent.summarize(prepared[6])
    prepared[6].rename('close').rename_axis('trade_date').to_csv(OUTPUT/'benchmark_input.csv')
    r._write_json(OUTPUT/'run_status.json',dict(status='corrected_fixed_accounts_complete',round=2,identity=identity,
        production_changed=False,new_alpha_claim=False,no_more_strategy_trials_authorized=True))
    print('[D56 repair] fixed-parameter second-round replay complete',flush=True)


if __name__=='__main__': run()
