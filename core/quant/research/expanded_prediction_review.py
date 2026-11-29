"""Rebuild D42 learning, scored outcomes and declared predictive gates."""
from pathlib import Path
import json
import numpy as np
import pandas as pd
from core.quant.research import strategy_one_d33_rank as r
from core.quant.research.strategy_one_d42 import OUTPUT
from core.quant.research.expanded_continuation import fit_and_predict,daily_spreads,prediction_gate
from core.quant.research.continuation_review import validate_targets


def review():
    panel=pd.read_parquet(OUTPUT/'continuation_panel.parquet')
    paths=pd.read_parquet(OUTPUT/'paths.parquet')
    source_checks=validate_targets(panel,paths)
    if not paths.loc[paths.episode_id.isin(panel.episode_id)].source_parity.all():
        raise ValueError('quarantined source in training')
    predicted,learning,quality=fit_and_predict(panel)
    saved=pd.read_parquet(OUTPUT/'predictions.parquet')
    pd.testing.assert_frame_equal(predicted,saved,check_exact=False,atol=1e-10,rtol=1e-10)
    frozen=json.loads((OUTPUT/'learning_audit.json').read_text(encoding='utf-8'))
    if json.dumps(learning,sort_keys=True)!=json.dumps(frozen,sort_keys=True):raise ValueError('annual model fit drift')
    for row in learning:
        if pd.Timestamp(row['max_maturity_date'])>=pd.Timestamp(f"{row['year']}-01-01"):
            raise ValueError('future training target')
        if abs(row['weight_sum']-row['episodes'])>1e-7:raise ValueError('repeated-state weight inflation')
    pd.testing.assert_frame_equal(quality,pd.read_csv(OUTPUT/'model_quality.csv'),check_dtype=False,rtol=1e-10,atol=1e-10)
    cached=pd.read_csv(OUTPUT/'daily_spreads.csv')
    for name,group in saved.groupby('candidate_id'):
        expected=daily_spreads(group).reset_index(drop=True)
        actual=cached.loc[cached.candidate_id.eq(name)].drop(columns='candidate_id').reset_index(drop=True)
        pd.testing.assert_frame_equal(expected,actual,check_dtype=False,rtol=1e-10,atol=1e-10)
    intervals=pd.read_csv(OUTPUT/'prediction_intervals.csv')
    if len(intervals)!=12:raise ValueError('missing trial family')
    if not np.allclose(r.holm_adjust(intervals.p_centered.tolist()),intervals.holm_p,equal_nan=True):
        raise ValueError('multiple testing adjustment drift')
    gates={name:prediction_gate(quality.loc[quality.candidate_id.eq(name)],
        intervals.loc[intervals.candidate_id.eq(name)]) for name in saved.candidate_id.unique()}
    if gates!=json.loads((OUTPUT/'prediction_gates.json').read_text(encoding='utf-8')):
        raise ValueError('saved predictive gate mismatch')
    registry=json.loads((OUTPUT/'prediction_registry.json').read_text(encoding='utf-8'))
    if registry['spec_sha256']!=r._sha256(OUTPUT/'PREDICTION_SPEC.md'):raise ValueError('prediction spec drift')
    for name,digest in registry['model_code_hashes'].items():
        if r._sha256(Path(__file__).with_name(name))!=digest:raise ValueError('prediction code drift')
    audit=dict(status='passed',source_target_checks=source_checks,prediction_rows=len(saved),annual_models=len(learning),
        strict_maturity=True,phase_episode_weights=True,models_and_predictions_reproduced=True,
        daily_spreads_reproduced=True,tests=12,authorized_candidates=[name for name,g in gates.items() if g['passed']],
        review_code_sha256=r._sha256(Path(__file__)))
    r._write_json(OUTPUT/'independent_prediction_review.json',audit)
    print('[D42 prediction review]',audit,flush=True)
    return audit


if __name__=='__main__':review()
