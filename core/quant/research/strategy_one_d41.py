"""D41 small conditional continuation study over frozen executable labels."""
from pathlib import Path
from dataclasses import asdict
import json
import numpy as np
import pandas as pd
from core.quant.data.repository import QuantRepository
from core.quant.research import strategy_one_d37 as replay
from core.quant.research import strategy_one_d33_rank as r
from core.quant.research.conditional_continuation import (
    FEATURES,EXTRA,extra_features,build_continuation_panel,annual_models,predict_pair,
    continuation_decision,ConditionalContinuationRules)
from core.quant.research.exit_path_review import review as review_paths

OUTPUT=Path('research/backtests/2026-10-11-d41-conditional-continuation')
SOURCE=Path('research/backtests/2026-10-10-d40-executable-exit-paths')
MODES=['top3_baseline','ridge_mean','ridge_joint','tree_mean','tree_joint']


def review_states(panel,models):
    findings={}
    keys=['ts_code','entry_date','trade_date']
    training=panel.copy()
    for c in keys[1:]:training[c]=pd.to_datetime(training[c]).dt.strftime('%Y-%m-%d')
    if training.duplicated(keys).any():raise ValueError('duplicate training states')
    for mode in MODES[1:]:
        samples=pd.read_csv(OUTPUT/mode/'state_samples.csv')
        if samples.empty:raise ValueError('zero observed model states')
        if not samples.actual_age.eq(samples.age).all():raise ValueError('state clock mismatch')
        matched=samples.merge(training,on=keys,validate='one_to_one',suffixes=('_live','_train'))
        if matched.empty:raise ValueError('no exact matched states')
        for c in FEATURES:
            if not np.allclose(matched[c+'_live'],matched[c+'_train'],equal_nan=True,rtol=1e-10,atol=1e-10):
                raise ValueError('training/live mismatch: '+c)
        family,kind=mode.split('_')
        checked=0
        for row in samples.itertuples():
            x=np.array([[getattr(row,c) for c in FEATURES]])
            if np.isfinite(x).all():
                year=pd.Timestamp(row.trade_date).year
                mean,risk=predict_pair(models[year][family],x)
                if abs(row.mean_prediction-mean[0])>1e-10 or abs(row.risk_prediction-risk[0])>1e-10:
                    raise ValueError('saved prediction mismatch')
                expected=continuation_decision(row.age,mean[0],risk[0],kind=='joint')
                actual=None if pd.isna(row.decision) else row.decision
                if expected!=actual:raise ValueError('policy mismatch')
                checked+=1
        findings[mode]=dict(live_states=len(samples),exact_training_state_matches=len(matched),
            finite_prediction_checks=checked,feature_count=len(FEATURES),all_matching=True)
    r._write_json(OUTPUT/'state_review.json',findings)
    return findings


def run():
    OUTPUT.mkdir(parents=True,exist_ok=True)
    r._write_json(OUTPUT/'source_review.json',review_paths(SOURCE))
    settings=r.QuantSettings.from_env()
    print('[D41] loading shared causal bars once',flush=True)
    prepared=list(r._prepare(settings))
    bars=prepared[1]
    repo=QuantRepository(settings.db_path,read_only=True)
    try:
        market=repo.load_market_states(pd.Timestamp('2016-01-04').date(),pd.Timestamp('2026-08-27').date(),'market.v1')
    finally:repo.close()
    raw=bars[['ts_code','trade_date','open','high','low','close','continuous_close','volume_shares']].copy()
    factor=raw.continuous_close/raw.close
    raw['continuous_high']=raw.high*factor;raw['continuous_low']=raw.low*factor
    extras=extra_features(raw,market)
    prepared[1]=bars.merge(extras,on=['ts_code','trade_date'],how='left',validate='one_to_one')
    paths=pd.read_csv(SOURCE/'paths.csv')
    panel=build_continuation_panel(paths,prepared[1])
    panel.to_parquet(OUTPUT/'continuation_panel.parquet',index=False)
    models,learning=annual_models(panel)
    r._write_json(OUTPUT/'learning_audit.json',learning)
    r._write_json(OUTPUT/'panel_audit.json',dict(rows=len(panel),episodes=panel.episode_id.nunique(),
        finite_rows=int(np.isfinite(panel[[*FEATURES,'target']].to_numpy(float)).all(axis=1).sum()),
        target='D40 executable risk40 cashflow minus executable immediate exit',features=FEATURES,
        strict_state_before_maturity=bool((pd.to_datetime(panel.trade_date)<pd.to_datetime(panel.maturity_date)).all())))
    if any(pd.Timestamp(x['max_maturity_date'])>=pd.Timestamp(f"{x['year']}-01-01") for x in learning):
        raise ValueError('immature training label')
    instances={}
    account_results={}
    class CapturedRules(ConditionalContinuationRules):
        def __init__(self,*args,mode,**kwargs):
            super().__init__(*args,mode=mode,**kwargs)
            instances[mode]=self
    original_engine=r.BacktestEngine
    class RecordedEngine(original_engine):
        def run(self,provider):
            result=super().run(provider)
            account_results[MODES[len(account_results)]]=result
            return result
    previous=(replay.OUTPUT,replay.MODES,replay.EntryAlignedExitRules,replay.frozen_models,r._prepare,r.BacktestEngine)
    try:
        replay.OUTPUT,replay.MODES,replay.EntryAlignedExitRules=OUTPUT,MODES,CapturedRules
        replay.frozen_models=lambda:models
        r._prepare=lambda _:tuple(prepared)
        r.BacktestEngine=RecordedEngine
        replay.run()
    finally:
        replay.OUTPUT,replay.MODES,replay.EntryAlignedExitRules,replay.frozen_models,r._prepare,r.BacktestEngine=previous
    for mode,result in account_results.items():
        pd.DataFrame([asdict(e) for e in result.corporate_actions],
            columns=['action_id','ts_code','effective_date','cash_amount','stock_shares']).to_csv(
                OUTPUT/mode/'corporate_actions.csv',index=False)
    for mode,rules in instances.items():
        pd.DataFrame(rules.requests).to_csv(OUTPUT/mode/'model_requests.csv',index=False)
    states=review_states(panel,models)
    # Keep provenance explicit: the reused runner's legacy model checksums are
    # not our training source. D41 annual models are in learning_audit.json.
    manifest=json.loads((OUTPUT/'manifest.json').read_text(encoding='utf-8'))
    manifest['input_hashes']={str(SOURCE/name):r._sha256(SOURCE/name)
        for name in ['paths.csv','fills.csv','orders.csv','actions.csv','manifest.json']}
    manifest['code_hashes'].update({name:r._sha256(Path(__file__).with_name(name))
        for name in ['strategy_one_d41.py','conditional_continuation.py','exit_path_review.py']})
    manifest['training']='D41 prior-year whole-episode matured D40 executable labels; no D35/D36 models'
    manifest['state_checks']=states
    manifest['output_hashes']={str(p.relative_to(OUTPUT)):r._sha256(p) for p in OUTPUT.rglob('*')
        if p.is_file() and p.name!='manifest.json'}
    r._write_json(OUTPUT/'manifest.json',manifest)
    registry=json.loads((OUTPUT/'registry.json').read_text(encoding='utf-8'))
    registry['model_training']=manifest['training']
    r._write_json(OUTPUT/'registry.json',registry)
    manifest['output_hashes']['registry.json']=r._sha256(OUTPUT/'registry.json')
    r._write_json(OUTPUT/'manifest.json',manifest)


if __name__=='__main__':run()
