"""Numerical bootstrap resolution correction; frozen trades never change."""
from pathlib import Path
import json
import numpy as np
import pandas as pd

from core.strategy_three.study import OUTPUT
from core.strategy_two.analysis import block_interval,holm
from core.strategy_two.inputs import sha256_file,_write_json


def check_resolution(resamples,family_size,alpha):
    minimum=2.*family_size/(resamples+1)
    if minimum>=alpha:raise ValueError('bootstrap resolution cannot reach registered Holm threshold')
    return minimum


def run():
    check_resolution(10000,64,.05)
    root=OUTPUT/'tail-entry-v1';output=root/'statistics-refined-v1'
    if output.exists():raise FileExistsError('fresh statistics output required')
    source=json.loads((root/'manifest.json').read_text(encoding='utf-8'))
    validation=json.loads((root/'VALIDATION.json').read_text(encoding='utf-8'))
    assert source['status']=='complete' and validation['status']=='pass'
    identities={str(p):sha256_file(p) for p in (root/'manifest.json',root/'VALIDATION.json',root/'summary.csv',
        root/'global-testing-family.csv',root/'paired-events.parquet',Path(__file__),
        OUTPUT/'TAIL-STATISTICAL-RESOLUTION-ADDENDUM.md')}
    old=pd.read_csv(root/'summary.csv');rows=old.to_dict('records')
    paired=pd.read_parquet(root/'paired-events.parquet')
    paired['signal_date']=pd.to_datetime(paired.signal_date).dt.date
    calendar=[pd.Timestamp(d).date() for d in source['calendar'] if d<=source['evaluation_signal_end']]
    tests=[]
    for row in rows:
        group=paired.loc[paired.cohort.eq(row['cohort'])&paired.policy.eq(row['policy'])]
        style=block_interval(group,calendar,n_resamples=10000,seed=20261027)
        assert np.isclose(style['mean'],row['style_increment'],rtol=0,atol=1e-12,equal_nan=True)
        row.update(style_ci_low=style['low'],style_ci_high=style['high'],style_p=style['p_value'])
        tests.append(dict(cohort=row['cohort'],policy=row['policy'],test='style',p_value=style['p_value']))
        if row['policy']!='pure_flight60':
            delta=group[['signal_date','delta_stop']].rename(columns={'delta_stop':'increment_10'})
            stats=block_interval(delta,calendar,n_resamples=10000,seed=20261027)
            assert np.isclose(stats['mean'],row['stop_delta'],rtol=0,atol=1e-12)
            row.update(stop_ci_low=stats['low'],stop_ci_high=stats['high'],stop_p=stats['p_value'])
            tests.append(dict(cohort=row['cohort'],policy=row['policy'],test='stop',p_value=stats['p_value']))
    previous=pd.read_csv(root/'global-testing-family.csv').iloc[:50][['cohort','policy','test','p_value']]
    family=pd.concat([previous,pd.DataFrame(tests)],ignore_index=True)
    assert len(family)==64 and len(tests)==14
    family['global_holm64']=holm(family.p_value.tolist(),family_size=64)
    lookup={(r.cohort,r.policy,r.test):r.global_holm64 for r in family.iloc[-14:].itertuples(index=False)}
    for row in rows:
        row['style_holm64']=lookup[row['cohort'],row['policy'],'style']
        row['stop_holm64']=lookup.get((row['cohort'],row['policy'],'stop'),np.nan)
        row['risk_improvement_evidence']=bool(row['risk_tradeoff_point'] and row.get('stop_ci_low',0)>0 and row['stop_holm64']<.05)
        row['candidate_pass']=bool((row['win_rate'] or 0)>=.55 and (row['mean_net_10'] or 0)>=.02
            and (row['profit_factor'] or 0)>=1.5 and (row['mean_net_20'] or 0)>0 and row['closed_trades']>=500
            and row['signal_days']>=100 and row['positive_years_2021_2025']>=4 and row['date_equal_net_10']>0
            and row['matching_coverage']>=.8 and (row['style_ci_low'] or 0)>0 and row['style_holm64']<.05)
    new=pd.DataFrame(rows)
    statistical=['style_ci_low','style_ci_high','style_p','stop_ci_low','stop_ci_high','stop_p',
                 'style_holm64','stop_holm64','risk_improvement_evidence','candidate_pass']
    pd.testing.assert_frame_equal(old.drop(columns=statistical),new.drop(columns=statistical),check_exact=True)
    order=family.p_value.sort_values(kind='stable')
    expected=np.maximum.accumulate(np.minimum(1.,order.to_numpy()*np.arange(64,0,-1)))
    assert np.allclose(family.loc[order.index,'global_holm64'],expected,rtol=0,atol=1e-12)
    for name,digest in identities.items():assert sha256_file(Path(name))==digest,name
    output.mkdir(parents=True)
    new.to_csv(output/'summary.csv',index=False);family.to_csv(output/'global-testing-family.csv',index=False)
    result=dict(status='complete',resamples=10000,block_days=20,seed=20261027,
        testing_family=64,current_tests=14,trades_recomputed=False,nonstatistical_columns_unchanged=True,
        arithmetic_verified=True,source_identities=identities,candidate_passes=int(new.candidate_pass.sum()),
        risk_evidence_passes=int(new.risk_improvement_evidence.sum()),goal_complete=False,
        output_hashes={n:sha256_file(output/n) for n in ('summary.csv','global-testing-family.csv')})
    _write_json(output/'manifest.json',result)
    print(json.dumps({k:result[k] for k in ('status','resamples','trades_recomputed','candidate_passes','risk_evidence_passes')}))


if __name__=='__main__':run()
