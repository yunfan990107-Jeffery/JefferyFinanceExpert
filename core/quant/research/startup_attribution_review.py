"""Saved-artifact review for D43; never changes model or account policy."""
from pathlib import Path
import json
import numpy as np
import pandas as pd
from core.quant.research import strategy_one_d33_rank as r
from core.quant.research.strategy_one_d42 import load_source, SOURCE, OUTPUT as D42
from core.quant.research.expanded_exit_paths import read_chunk
from core.quant.research.conditional_continuation import fit_pair, predict_pair
from core.quant.research.holding_state_exit import episode_weights
from core.quant.research.continuation_review import quality_metrics
from core.quant.research.startup_attribution import GROUPS, KEYS, training_rows, calibration
from core.quant.research.strategy_one_d43 import OUTPUT, evaluate, check_buys, verify_source


def same_table(saved, expected, keys):
    left, right = saved.sort_values(keys).reset_index(drop=True), expected.sort_values(keys).reset_index(drop=True)
    pd.testing.assert_frame_equal(left,right,check_dtype=False,rtol=1e-12,atol=1e-12)


def review():
    verify_source()
    registry = json.loads((OUTPUT/'snapshot_registry.json').read_text(encoding='utf-8'))
    for section in ['source_hashes','code_hashes']:
        for name, digest in registry[section].items():
            if r._sha256(Path(name)) != digest:raise ValueError('D43 identity drift: '+name)
    if r._sha256(OUTPUT/'SPEC.md')!=registry['spec_sha256']:raise ValueError('D43 spec drift')
    root = OUTPUT/'chunks'/registry['identity'][:16]
    chunks = [read_chunk(folder,registry['identity']) for folder in sorted(root.iterdir()) if folder.is_dir()]
    states = pd.read_parquet(OUTPUT/'snapshots.parquet')
    buys = pd.read_parquet(OUTPUT/'buys.parquet')
    same_table(states,pd.concat([c['states'] for c in chunks],ignore_index=True),KEYS)
    same_table(buys,pd.concat([c['buys'] for c in chunks],ignore_index=True),['episode_id'])
    if states.duplicated(KEYS).any() or buys.episode_id.duplicated().any():raise ValueError('snapshot duplicate')
    _,source_buys,_,_ = load_source()
    check_buys(buys,source_buys)
    panel = pd.read_parquet(OUTPUT/'panel.parquet')
    source = pd.read_parquet(D42/'continuation_panel.parquet')
    source = source.loc[source.phase.eq('startup')].copy()
    same_table(panel[list(source.columns)],source,KEYS)
    same_table(panel[list(states.columns)],
               source[KEYS].merge(states,on=KEYS,validate='one_to_one')[list(states.columns)],KEYS)
    merged = states.merge(buys,on='episode_id',validate='many_to_one',suffixes=('','_buy'))
    cost = merged.price*merged.quantity+merged.commission+merged.stamp_duty+merged.transfer_fee
    if not np.allclose(merged.average_cost*merged.total_shares,cost,rtol=0,atol=1e-7):
        raise ValueError('fee-inclusive snapshot cost mismatch')
    expected = merged.raw_close/(merged.average_cost*.93)-1
    if not np.allclose(merged.stop_distance,expected,rtol=0,atol=1e-12) or not merged.stop_distance.gt(0).all():
        raise ValueError('stop distance / original stop precedence mismatch')
    predictions = pd.read_parquet(OUTPUT/'predictions.parquet')
    saved_models = json.loads((OUTPUT/'learning_audit.json').read_text(encoding='utf-8'))
    qualities, calibrations = [], []
    finite = np.isfinite(panel[[*GROUPS['full'],'target']].to_numpy(float)).all(axis=1)
    reference_keys = None
    for name in GROUPS:
        part = predictions.loc[predictions.candidate_id.eq(name)]
        keys = set(map(tuple,part[KEYS].to_numpy()))
        if reference_keys is not None and keys!=reference_keys:raise ValueError('different contrast samples')
        reference_keys = keys
    for item in saved_models:
        year,name = item['year'],item['candidate_id']
        features = GROUPS[name]
        train = training_rows(panel,f'{year}-01-01',GROUPS['full'])
        test = panel.loc[finite & pd.to_datetime(panel.trade_date).dt.year.eq(year)]
        weights = episode_weights(train).to_numpy(float)
        max_maturity = pd.to_datetime(train.maturity_date).max()
        if max_maturity>=pd.Timestamp(f'{year}-01-01') or max_maturity.date().isoformat()!=item['max_maturity_date']:
            raise ValueError('whole episode future label leakage')
        if not np.isclose(weights.sum(),train.episode_id.nunique()) or len(train)!=item['rows']:
            raise ValueError('episode weight/count drift')
        model = fit_pair(train[features].to_numpy(float),train.target.to_numpy(float),weights,'ridge')
        if json.dumps(model,sort_keys=True)!=json.dumps(item['model'],sort_keys=True):raise ValueError('annual fit drift')
        mean,risk = predict_pair(model,test[features].to_numpy(float))
        expected = test[[*KEYS,'target']].copy()
        expected['mean_prediction'],expected['risk_prediction'] = mean,risk
        saved = predictions.loc[predictions.candidate_id.eq(name)&predictions.year.eq(year)]
        same_table(saved[list(expected.columns)],expected,KEYS)
        prior = float(np.average(train.target.lt(-.03),weights=weights))
        qualities.append(dict(candidate_id=name,year=year,rows=len(test),episodes=test.episode_id.nunique(),
            **quality_metrics(test.target.to_numpy(float),mean,risk,episode_weights(test).to_numpy(float),prior)))
        bins = calibration(saved);bins['candidate_id']=name;bins['year']=year;calibrations.append(bins)
    quality = pd.DataFrame(qualities)
    same_table(pd.read_csv(OUTPUT/'model_quality.csv'),quality,['candidate_id','year'])
    same_table(pd.read_csv(OUTPUT/'calibration.csv'),pd.concat(calibrations,ignore_index=True),['candidate_id','year','bin'])
    calendar = pd.DatetimeIndex(pd.read_csv(SOURCE/'equity.csv').trade_date)
    calendar = calendar[calendar>=pd.Timestamp('2016-01-04')]
    paired,absolute,daily,gates = evaluate(predictions,quality,calendar)
    same_table(pd.read_csv(OUTPUT/'paired_intervals.csv'),paired,['candidate_id','metric','period'])
    same_table(pd.read_csv(OUTPUT/'strata_intervals.csv'),absolute,['candidate_id','period'])
    same_table(pd.read_csv(OUTPUT/'daily_strata.csv'),daily,['candidate_id','trade_date'])
    if gates!=json.loads((OUTPUT/'prediction_gates.json').read_text(encoding='utf-8')):raise ValueError('gate drift')
    if len(saved_models)!=36 or len(paired)!=24 or len(absolute)!=18:raise ValueError('declared test census drift')
    result = dict(status='passed',chunks=len(chunks),source_startup_states=len(panel),
        causal_snapshots=len(states),original_buys=len(buys),annual_models=len(saved_models),
        predictions=len(predictions),same_sample_all_groups=True,fee_inclusive_cost_checked=True,
        strict_whole_episode_maturity=True,paired_tests=len(paired),strata_tests=len(absolute),
        account_candidates=[n for n,g in gates.items() if g['passed']],formal_strategy='unchanged D23',
        review_code_sha256=r._sha256(Path(__file__)))
    r._write_json(OUTPUT/'independent_review.json',result)
    return result


if __name__=='__main__':
    print(review())
