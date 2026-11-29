"""Metadata-only recovery: keep key fields in frozen reference row dictionaries."""
import argparse
from datetime import date
import json
from pathlib import Path
import time

import pandas as pd

from core.strategy_three.profit_study import assert_parity
from core.strategy_three.stall4 import select_operational
from core.strategy_three.stall4_study import analyze, KEYS
from core.strategy_three.strict12_baseline import verify_baseline
from core.strategy_three.study import OUTPUT
from core.strategy_two.inputs import _write_json, sha256_file


def reference_index(frame):
    if frame.duplicated(['ts_code', 'signal_date']).any():
        raise ValueError('duplicate frozen reference key')
    return {(r['ts_code'], r['signal_date']): r for r in frame.to_dict('records')}


def run(source, output):
    source, output = Path(source).resolve(), Path(output).resolve()
    if output.exists():
        raise FileExistsError('fresh recovery output required')
    source_manifest = source / 'manifest.json'
    failed = json.loads(source_manifest.read_text(encoding='utf-8'))
    assert failed['status'] == 'failed' and failed['error'] == "KeyError: 'ts_code'"
    assert failed['audited_events'] == 11188 and len(failed['raw_event_parts']) == 55
    verify_baseline()
    for p, h in failed['source_identities'].items():
        assert sha256_file(p) == h, p
    for p in failed['raw_event_parts']:
        assert sha256_file(source / p['path']) == p['sha256']
    output.mkdir(parents=True)
    start = time.monotonic()
    manifest = dict(failed)
    manifest.pop('error')
    manifest.update(status='running', phase='metadata_recovery', events_recomputed=False,
        new_inputs_recomputed=False, recovered_from=str(source), source_identities=dict(failed['source_identities']),
        raw_event_parts=[dict(p, path=str((source / p['path']).resolve())) for p in failed['raw_event_parts']])
    for p in (Path(__file__), source_manifest, source / 'input-freeze.json', source / 'fixed-entry-links.parquet'):
        manifest['source_identities'][str(p)] = sha256_file(p)
    for p in manifest['raw_event_parts']:
        manifest['source_identities'][p['path']] = p['sha256']
    _write_json(output / 'manifest.json', manifest)
    try:
        parent = json.loads(Path(failed['parent_manifest']).read_text(encoding='utf-8'))
        refs = []
        for p in parent['event_parts']:
            f = pd.read_parquet(p['path'])
            refs.append(f.loc[f.cohort.eq('strict12_proxy') & f.policy.eq('pure_flight60')])
        refs = pd.concat(refs, ignore_index=True)
        refs['signal_date'] = pd.to_datetime(refs.signal_date).dt.date
        old = reference_index(refs)
        assert len(old) == 2578
        refs[['ts_code', 'signal_date']].to_parquet(output / 'fixed-entry-links.parquet', index=False)
        manifest['fixed_entry_sha256'] = sha256_file(output / 'fixed-entry-links.parquet')
        _write_json(output / 'input-freeze.json', dict(source_identities=manifest['source_identities'],
            raw_event_parts=manifest['raw_event_parts'], fixed_entry_sha256=manifest['fixed_entry_sha256'],
            events_recomputed=False, strategy_or_thresholds_changed=False))
        manifest['input_freeze_sha256'] = sha256_file(output / 'input-freeze.json')
        raw = pd.concat([pd.read_parquet(p['path']) for p in manifest['raw_event_parts']], ignore_index=True)
        raw['signal_date'] = pd.to_datetime(raw.signal_date).dt.date
        assert len(raw) == 11188 and not raw.duplicated(KEYS).any()
        calendar = [date.fromisoformat(d) for d in manifest['calendar']]
        indices, links = {d: i for i, d in enumerate(calendar)}, []
        for (policy, bp), group in raw.groupby(['policy', 'bp'], sort=True):
            operative = select_operational(group, indices, len(calendar))
            links.append(operative[KEYS].assign(queue='operational'))
            fixed = group.merge(refs[['ts_code', 'signal_date']], on=['ts_code', 'signal_date'], validate='one_to_one')
            assert len(fixed) == len(refs)
            links.append(fixed[KEYS].assign(queue='fixed_entry'))
            if policy == 'pure_flight60' and bp == 10:
                assert set(map(tuple, operative[['ts_code', 'signal_date']].to_numpy())) == set(old)
                for event in operative.to_dict('records'):
                    assert_parity({k: v for k, v in event.items() if k != 'bp'}, old[(event['ts_code'], event['signal_date'])])
        links = pd.concat(links, ignore_index=True)
        links.to_parquet(output / 'selection-links.parquet', index=False)
        rows = analyze(raw, links, calendar, output)
        verify_baseline()
        for p, h in manifest['source_identities'].items():
            assert sha256_file(p) == h, p
        manifest.update(status='complete', phase='complete', elapsed_seconds=time.monotonic() - start,
            artifacts={str(p.relative_to(output)): sha256_file(p) for p in output.rglob('*') if p.is_file() and p.name != 'manifest.json'})
        _write_json(output / 'manifest.json', manifest)
        print(pd.DataFrame(rows)[['queue', 'policy', 'bp', 'closed_trades', 'win_rate', 'mean_actual', 'profit_factor']].to_string(index=False), flush=True)
    except Exception as exc:
        manifest.update(status='failed', error=f'{type(exc).__name__}: {exc}')
        _write_json(output / 'manifest.json', manifest)
        raise


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--source', type=Path, default=OUTPUT / 'strict12-stall4-v1')
    parser.add_argument('--output', type=Path, default=OUTPUT / 'strict12-stall4-v2')
    args = parser.parse_args()
    run(args.source, args.output)
