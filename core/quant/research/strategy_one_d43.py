"""Reproducible D43 startup attribution; no account-policy tuning."""
from pathlib import Path
import argparse
import hashlib
import json
import time
import numpy as np
import pandas as pd
from core.quant.research import strategy_one_d33_rank as r
from core.quant.research.strategy_one_d42 import OUTPUT as D42, SOURCE, prepare
from core.quant.research.expanded_exit_paths import read_chunk, write_chunk
from core.quant.research.startup_attribution import (
    GROUPS, CONTRASTS, KEYS, snapshot_episode, fit_models, risk_strata,
    paired_brier, calibration, increment_gate)

OUTPUT = Path('research/backtests/2026-10-15-d43-startup-attribution')
PERIODS = [('full',2021,2026), ('2021-2024',2021,2024), ('2025-2026',2025,2026)]


def verify_source():
    manifest = json.loads((D42/'manifest.json').read_text(encoding='utf-8'))
    for name, digest in manifest['output_hashes'].items():
        if r._sha256(D42/name) != digest:
            raise ValueError('D42 output drift: '+name)
    for name, digest in manifest['dependency_disk_hashes'].items():
        if r._sha256(Path(name)) != digest:
            raise ValueError('D42 dependency drift: '+name)
    for name, digest in manifest['code_hashes'].items():
        if r._sha256(Path(__file__).with_name(name)) != digest:
            raise ValueError('D42 code drift: '+name)
    return manifest


def snapshots():
    verify_source()
    panel = pd.read_parquet(D42/'continuation_panel.parquet')
    panel = panel.loc[panel.phase.eq('startup')].copy()
    entries, buys, _, _, histories, calendar, action_map, costs, dependency, _ = prepare()
    ids = set(panel.episode_id)
    entries = [e for e in entries if e.episode_id in ids]
    identity = dict(spec_sha256=r._sha256(OUTPUT/'SPEC.md'),
        code_hashes={str(Path(__file__).with_name(n)):r._sha256(Path(__file__).with_name(n))
                     for n in ['startup_attribution.py','strategy_one_d43.py']},
        source_hashes={str(D42/n):r._sha256(D42/n) for n in ['manifest.json','continuation_panel.parquet']},
        execution_dependencies=dependency)
    stamp = hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()
    root = OUTPUT/'chunks'/stamp[:16]
    states, reproduced = [], []
    started = time.perf_counter()
    total = (len(entries)+255)//256
    for number, start in enumerate(range(0,len(entries),256)):
        folder = root/f'{number:04d}'
        frames = read_chunk(folder,stamp)
        if frames is None:
            batch = [snapshot_episode(e,histories[e.ts_code],calendar,
                action_map.get(e.ts_code,pd.DataFrame()),costs) for e in entries[start:start+256]]
            frames = dict(states=pd.concat([x[0] for x in batch],ignore_index=True),
                          buys=pd.concat([x[1] for x in batch],ignore_index=True))
            check_buys(frames['buys'],buys)
            write_chunk(folder,stamp,frames)
        check_buys(frames['buys'],buys)
        states.append(frames['states']);reproduced.append(frames['buys'])
        r._write_json(OUTPUT/'run_status.json',dict(status='snapshots_running',identity=stamp,
            completed_chunks=number+1,total_chunks=total,seconds=time.perf_counter()-started))
        print(f'[D43] snapshots {number+1}/{total} {time.perf_counter()-started:.0f}s',flush=True)
    state = pd.concat(states,ignore_index=True)
    actual = pd.concat(reproduced,ignore_index=True)
    if actual.episode_id.duplicated().any() or set(actual.episode_id)!=ids:
        raise ValueError('snapshot episode census mismatch')
    joined = panel.merge(state,on=KEYS,how='left',validate='one_to_one',indicator=True)
    if not joined._merge.eq('both').all():
        raise ValueError('D42 startup state absent from causal replay')
    joined = joined.drop(columns='_merge')
    joined.to_parquet(OUTPUT/'panel.parquet',index=False)
    state.to_parquet(OUTPUT/'snapshots.parquet',index=False)
    actual.to_parquet(OUTPUT/'buys.parquet',index=False)
    r._write_json(OUTPUT/'snapshot_registry.json',dict(identity=stamp,**identity))
    r._write_json(OUTPUT/'snapshot_audit.json',dict(episodes=len(entries),states=len(state),panel_rows=len(joined),
        finite_rows=int(np.isfinite(joined[GROUPS['full']].to_numpy(float)).all(axis=1).sum()),
        pending_stock_states=int(joined.pending_shares.gt(0).sum()),
        cash_receivable_states=int(joined.cash_receivable.gt(0).sum()),all_buys_match=True))


def check_buys(actual, source):
    source = source.loc[actual.episode_id].reset_index()
    for col in ['quantity','price','commission','stamp_duty','transfer_fee','slippage']:
        if not np.allclose(actual[col].to_numpy(float),source[col].to_numpy(float),rtol=0,atol=1e-7):
            raise ValueError('original buy drift: '+col)
    if list(actual.ts_code)!=list(source.ts_code) or list(actual.trade_date.map(str))!=list(source.trade_date.map(str)):
        raise ValueError('original buy identity/date drift')


def infer(series, calendar):
    series = series.copy()
    series.index = pd.DatetimeIndex(series.index)
    result = []
    for period, lo, hi in PERIODS:
        cal = calendar[(calendar.year>=lo)&(calendar.year<=hi)]
        delta = series.loc[(series.index.year>=lo)&(series.index.year<=hi)]
        result.append(dict(period=period,**r.calendar_bootstrap(delta,cal,block_length=60,samples=1000,seed=7)))
    return result


def adjust(rows):
    for row, p in zip(rows,r.holm_adjust([x['p_centered'] for x in rows])):
        row['holm_p'] = p
    return pd.DataFrame(rows)


def evaluate(predictions,quality,calendar):
    strata = {name:risk_strata(part) for name,part in predictions.groupby('candidate_id')}
    absolute, contrasts, daily = [], [], []
    for name, frame in strata.items():
        frame['candidate_id'] = name
        daily.append(frame)
        absolute.extend([dict(candidate_id=name,**row) for row in infer(frame.set_index('trade_date').risk_gap,calendar)])
    for candidate,baseline in CONTRASTS:
        paired = paired_brier(predictions.loc[predictions.candidate_id.eq(candidate)],
                              predictions.loc[predictions.candidate_id.eq(baseline)])
        gap = strata[candidate].set_index('trade_date').risk_gap-strata[baseline].set_index('trade_date').risk_gap
        for metric, series in [('brier',paired.set_index('trade_date').improvement),('risk_gap',gap.dropna())]:
            contrasts.extend([dict(candidate_id=candidate,baseline=baseline,metric=metric,**row) for row in infer(series,calendar)])
    contrasts,absolute = adjust(contrasts),adjust(absolute)
    gates = {name:increment_gate(quality.loc[quality.candidate_id.eq(name)],quality.loc[quality.candidate_id.eq('joint')],
        contrasts.loc[contrasts.candidate_id.eq(name)],absolute.loc[absolute.candidate_id.eq(name)])
        for name in ['price','volume','full']}
    return contrasts,absolute,pd.concat(daily,ignore_index=True),gates


def run_models():
    registry = json.loads((OUTPUT/'snapshot_registry.json').read_text(encoding='utf-8'))
    for name,digest in registry['code_hashes'].items():
        if r._sha256(Path(name))!=digest:raise ValueError('snapshot code drift')
    panel = pd.read_parquet(OUTPUT/'panel.parquet')
    predictions, learning, quality = fit_models(panel)
    predictions.to_parquet(OUTPUT/'predictions.parquet',index=False)
    r._write_json(OUTPUT/'learning_audit.json',learning)
    quality.to_csv(OUTPUT/'model_quality.csv',index=False)
    calendar = pd.DatetimeIndex(pd.read_csv(SOURCE/'equity.csv').trade_date)
    calendar = calendar[calendar>=pd.Timestamp('2016-01-04')]
    contrasts,absolute,daily,gates = evaluate(predictions,quality,calendar)
    contrasts.to_csv(OUTPUT/'paired_intervals.csv',index=False)
    absolute.to_csv(OUTPUT/'strata_intervals.csv',index=False)
    daily.to_csv(OUTPUT/'daily_strata.csv',index=False)
    r._write_json(OUTPUT/'prediction_gates.json',gates)
    calibrations=[]
    for (name,year),group in predictions.groupby(['candidate_id','year']):
        bins=calibration(group);bins['candidate_id']=name;bins['year']=year;calibrations.append(bins)
    pd.concat(calibrations,ignore_index=True).to_csv(OUTPUT/'calibration.csv',index=False)
    r._write_json(OUTPUT/'run_status.json',dict(status='models_complete',identity=registry['identity'],
        predictions=len(predictions),models=len(learning),account_candidates=[n for n,g in gates.items() if g['passed']]))
    print('[D43] complete', {n:g['passed'] for n,g in gates.items()},flush=True)


if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('--models-only',action='store_true')
    args=parser.parse_args()
    if not args.models_only:snapshots()
    run_models()
