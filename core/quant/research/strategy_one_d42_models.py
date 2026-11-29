"""D42 feature cache and preregistered phased predictive evaluation."""
from pathlib import Path
from datetime import date
import argparse
import hashlib
import json
import numpy as np
import pandas as pd
from core.quant.config import QuantSettings
from core.quant.data.repository import QuantRepository
from core.quant.research import strategy_one_d33_rank as r
from core.quant.research.strategy_one_d31 import FROZEN
from core.quant.research.strategy_one_unlimited import validate_frozen_inputs
from core.quant.research.strategy_one_d31_rules import build_technical_state
from core.quant.research.conditional_continuation import FEATURES,extra_features
from core.quant.research.expanded_continuation import build_panel,fit_and_predict,daily_spreads,prediction_gate
from core.quant.research.strategy_one_d42 import OUTPUT,SOURCE


def prepare_features():
    settings=QuantSettings.from_env()
    frozen=json.loads(FROZEN.read_text(encoding='utf-8'))
    validate_frozen_inputs(frozen,settings)
    identity=dict(source_sha=r._sha256(SOURCE/'manifest.json'),period=frozen['period'],
        database_version=json.loads((SOURCE/'manifest.json').read_text())['database_version'],warmup='2015-01-01',
        code_hashes={n:r._sha256(Path(__file__).with_name(n)) for n in
            ['strategy_one_d42_models.py','strategy_one_d31_rules.py','conditional_continuation.py']})
    stamp=hashlib.sha256(json.dumps(identity,sort_keys=True).encode()).hexdigest()[:20]
    folder=Path('data/quant/research_cache/d42-features');folder.mkdir(parents=True,exist_ok=True)
    path=folder/(stamp+'.parquet');marker=folder/(stamp+'.json')
    if marker.exists():
        saved=json.loads(marker.read_text(encoding='utf-8'))
        if saved['identity']!=identity or r._sha256(path)!=saved['sha256']:raise ValueError('feature cache drift')
    else:
        fills=pd.read_csv(SOURCE/'fills.csv');codes=sorted(fills.ts_code.unique())
        repo=QuantRepository(settings.db_path,read_only=True)
        try:
            end=date.fromisoformat(frozen['period']['end'])
            factors=repo.load_standard_bars(date(2015,1,1),end,codes)
            market=repo.load_market_states(date(2015,1,1),end,'market.v1')
            if repo.data_version()!=identity['database_version']:raise ValueError('database version drift')
        finally:repo.close()
        print('[D42 models] preparing causal features once',len(factors),flush=True)
        technical=build_technical_state(factors)
        extras=extra_features(factors,market)
        keys=['ts_code','trade_date']
        state=factors[keys+['open','close','continuous_close']].merge(
            technical[keys+['ordinal','ma5','ma20','low_volatility','momentum_change']],on=keys,validate='one_to_one')
        state=state.merge(extras,on=keys,validate='one_to_one')
        state.to_parquet(path,index=False)
        saved=dict(identity=identity,sha256=r._sha256(path),path=str(path),rows=len(state))
        r._write_json(marker,saved)
    r._write_json(OUTPUT/'feature_cache.json',saved)
    print('[D42 models] verified reusable feature cache',saved['rows'],flush=True)
    return path


def run(features_only=False):
    path=prepare_features()
    if features_only:return
    status=json.loads((OUTPUT/'run_status.json').read_text(encoding='utf-8'))
    if status['status']!='paths_complete':raise ValueError('expanded paths not complete')
    paths=pd.read_parquet(OUTPUT/'paths.parquet')
    panel=build_panel(paths,pd.read_parquet(path))
    panel.to_parquet(OUTPUT/'continuation_panel.parquet',index=False)
    r._write_json(OUTPUT/'panel_audit.json',dict(rows=len(panel),episodes=panel.episode_id.nunique(),
        finite_rows=int(np.isfinite(panel[FEATURES].to_numpy(float)).all(axis=1).sum()),features=FEATURES,
        phase_episodes=panel.groupby('phase').episode_id.nunique().to_dict()))
    print('[D42 models] phased fitting',len(panel),'states',panel.episode_id.nunique(),'episodes',flush=True)
    predictions,learning,quality=fit_and_predict(panel)
    predictions.to_parquet(OUTPUT/'predictions.parquet',index=False)
    r._write_json(OUTPUT/'learning_audit.json',learning)
    quality.to_csv(OUTPUT/'model_quality.csv',index=False)
    calendar=pd.DatetimeIndex(pd.read_csv(SOURCE/'equity.csv').trade_date)
    calendar=calendar[calendar>=pd.Timestamp('2016-01-04')]
    intervals=[];spreads=[]
    for name,part in predictions.groupby('candidate_id'):
        daily=daily_spreads(part)
        daily['candidate_id']=name;spreads.append(daily)
        values=daily.set_index(pd.to_datetime(daily.trade_date)).spread
        for period,lo,hi in [('full',2021,2026),('2021-2024',2021,2024),('2025-2026',2025,2026)]:
            cal=calendar[(calendar.year>=lo)&(calendar.year<=hi)]
            delta=values.loc[(values.index.year>=lo)&(values.index.year<=hi)]
            intervals.append(dict(candidate_id=name,period=period,**r.calendar_bootstrap(delta,cal,block_length=60,samples=1000,seed=7)))
    for row,adjusted in zip(intervals,r.holm_adjust([v['p_centered'] for v in intervals])):row['holm_p']=adjusted
    intervals=pd.DataFrame(intervals)
    intervals.to_csv(OUTPUT/'prediction_intervals.csv',index=False)
    pd.concat(spreads,ignore_index=True).to_csv(OUTPUT/'daily_spreads.csv',index=False)
    gates={name:prediction_gate(quality.loc[quality.candidate_id.eq(name)],
            intervals.loc[intervals.candidate_id.eq(name)]) for name in predictions.candidate_id.unique()}
    r._write_json(OUTPUT/'prediction_gates.json',gates)
    r._write_json(OUTPUT/'prediction_registry.json',dict(spec_sha256=r._sha256(OUTPUT/'PREDICTION_SPEC.md'),
        candidates=list(gates),features=FEATURES,model_code_hashes={n:r._sha256(Path(__file__).with_name(n))
            for n in ['strategy_one_d42_models.py','expanded_continuation.py','conditional_continuation.py']},
        blocks=60,bootstrap_samples=1000,seed=7,formal_strategy='unchanged D23'))
    print('[D42 models] prediction gates',gates,flush=True)


if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('--features-only',action='store_true')
    run(parser.parse_args().features_only)
