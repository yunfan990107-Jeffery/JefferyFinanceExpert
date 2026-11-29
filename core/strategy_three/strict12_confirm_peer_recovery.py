"""Metadata-only recovery of a fully computed confirmation control cache."""
import argparse
from datetime import date
import json
from pathlib import Path
import time

import pandas as pd

from core.strategy_three.strict12_baseline import verify_baseline
from core.strategy_three.strict12_confirm_peer_analysis import analyze_pairs
from core.strategy_three.strict12_confirm_peers import MODES, pair_confirmation_events
from core.strategy_three.study import OUTPUT
from core.strategy_two.inputs import _write_json, sha256_file

RAW = OUTPUT / 'strict12-confirm-peers-v1'
REFERENCE = OUTPUT / 'strict12-confirm-events-v1'


def run(output):
    output = Path(output).resolve()
    if output.exists():
        raise FileExistsError('fresh recovery output required')
    raw_manifest = RAW / 'manifest.json'
    source = json.loads(raw_manifest.read_text(encoding='utf-8'))
    assert source['status'] == 'failed' and "has no attribute 'ne'" in source['error']
    assert sum(p['rows'] for p in source['control_parts']) == 2 * source['unique_control_code_days']
    identities = dict(source['source_identities'])
    assert sha256_file(RAW / 'input-freeze.json') == source['input_freeze_sha256']
    freeze = json.loads((RAW / 'input-freeze.json').read_text(encoding='utf-8'))
    for name, key in [('matches.parquet', 'match_sha256'), ('raw-signals.parquet', 'raw_signal_sha256'),
                      ('control-requests.parquet', 'request_sha256')]:
        assert sha256_file(RAW / name) == freeze[key]
        identities[str(RAW / name)] = freeze[key]
    for part in source['control_parts'] + source['universe_parts']:
        path = RAW / part['path']
        assert sha256_file(path) == part['sha256']
        identities[str(path)] = part['sha256']
    for path in (raw_manifest, RAW / 'input-freeze.json', Path(__file__), Path(__file__).with_name('strict12_confirm_peer_analysis.py')):
        identities[str(path)] = sha256_file(path)
    for p, h in identities.items():
        assert sha256_file(p) == h, p
    verify_baseline()
    output.mkdir(parents=True)
    start = time.monotonic()
    manifest = {**source, 'status': 'running', 'phase': 'metadata_recovery', 'source_identities': identities,
        'raw_run': str(RAW), 'events_recomputed': False}
    manifest.pop('error')
    _write_json(output / 'manifest.json', manifest)
    try:
        rm = json.loads((REFERENCE / 'manifest.json').read_text(encoding='utf-8'))
        targets = pd.concat([pd.read_parquet(REFERENCE / p['path']) for p in rm['event_parts']], ignore_index=True)
        targets = targets.loc[targets.entry_mode.isin(MODES)].copy()
        controls = pd.concat([pd.read_parquet(RAW / p['path']) for p in source['control_parts']], ignore_index=True)
        links = pd.read_parquet(RAW / 'matches.parquet')
        for f, c in ((targets, 'signal_date'), (controls, 'signal_date'), (links, 'trade_date')):
            f[c] = pd.to_datetime(f[c]).dt.date
        assert len(targets) == 1662
        targets.to_parquet(output / 'targets.parquet', index=False)
        paired = pair_confirmation_events(targets, links, controls)
        paired.to_parquet(output / 'paired-events.parquet', index=False)
        calendar = [date.fromisoformat(d) for d in source['calendar'] if d <= '2026-07-03']
        absolute = {c['entry_mode']: c['exploratory_candidate'] for c in json.loads((REFERENCE / 'candidate-checks.json').read_text(encoding='utf-8'))}
        rows, annual, comparisons, family = analyze_pairs(paired, calendar, pd.read_csv(REFERENCE / 'testing-family.csv'), absolute)
        for name, table in (('summary', rows), ('annual', annual), ('comparisons', comparisons)):
            pd.DataFrame(table).to_csv(output / f'{name}.csv', index=False)
        family.to_csv(output / 'testing-family.csv', index=False)
        for p, h in identities.items():
            assert sha256_file(p) == h, p
        manifest.update(status='complete', phase='complete', elapsed_seconds=time.monotonic() - start,
            candidate_passes=sum(r['candidate_pass'] for r in rows),
            artifacts={p.name: sha256_file(p) for p in output.iterdir() if p.is_file() and p.name != 'manifest.json'})
        _write_json(output / 'manifest.json', manifest)
        print(pd.DataFrame(rows).to_string(index=False), flush=True)
    except Exception as exc:
        manifest.update(status='failed', error=f'{type(exc).__name__}: {exc}')
        _write_json(output / 'manifest.json', manifest)
        raise


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--output', type=Path, default=OUTPUT / 'strict12-confirm-peers-v2')
    run(parser.parse_args().output)
