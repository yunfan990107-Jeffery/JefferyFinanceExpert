"""Freeze label-free delayed-entry coverage before calculating any new returns."""
import argparse
import json
from pathlib import Path
import time

import pandas as pd

from core.strategy_three.strict12_baseline import verify_baseline
from core.strategy_three.strict12_confirmation import MODES, confirmed_entries
from core.strategy_three.study import OUTPUT
from core.strategy_two.inputs import ROOT, _write_json, sha256_file


def run(output):
    output = Path(output).resolve()
    if output.exists():
        raise FileExistsError('fresh confirmation census required')
    baseline = verify_baseline()
    parent_path = ROOT / baseline['reference_run'] / 'manifest.json'
    parent = json.loads(parent_path.read_text(encoding='utf-8'))
    assert parent['status'] == 'complete'
    output.mkdir(parents=True)
    start = time.monotonic()
    manifest = dict(status='running', phase='input_freeze', baseline_id='strategy03.strict12.v1',
        entry_rules_changed=False, new_returns_calculated=False, goal_complete=False,
        parent_manifest=str(parent_path), calendar=parent['calendar'],
        signal_parts=parent['input_parts'], quote_parts=parent['quote_parts'], source_identities={})
    _write_json(output / 'manifest.json', manifest)
    try:
        ids = dict(parent['source_identities'])
        for p, h in ids.items():
            assert sha256_file(p) == h, p
        for p in parent['input_parts']:
            assert sha256_file(p['path']) == p['sha256']
            ids[p['path']] = p['sha256']
        for p in (parent_path, Path(__file__), Path(__file__).with_name('strict12_confirmation.py'),
                  Path(__file__).with_name('signals.py'), OUTPUT / 'STRICT12-CONFIRM-PROTOCOL.md'):
            ids[str(p)] = sha256_file(p)
        manifest['source_identities'] = ids
        _write_json(output / 'input-freeze.json', dict(source_identities=ids, modes=list(MODES),
            signal_parts=parent['input_parts'], quote_parts=parent['quote_parts'], new_outcomes_read=False))
        manifest.update(input_freeze_sha256=sha256_file(output / 'input-freeze.json'), phase='census',
            occurrence_parts=[], setup_parts=[], raw_setups=0, quote_rows=0)
        _write_json(output / 'manifest.json', manifest)
        calendar = parent['calendar']
        counts = {mode: dict(raw_setups=0, confirmed=0, no_signal=0, incomplete_window=0) for mode in MODES}
        for number, part in enumerate(parent['input_parts']):
            quotes = pd.read_parquet(parent['quote_parts'][number])
            signals = pd.read_parquet(part['path'], columns=['ts_code', 'trade_date', 'strict12_proxy', 'c12_risk'])
            for table in (quotes, signals):
                table['trade_date'] = pd.to_datetime(table.trade_date).dt.date
            frame = quotes.merge(signals, on=['ts_code', 'trade_date'], validate='one_to_one')
            manifest['quote_rows'] += len(frame)
            occurrences, preparations = [], []
            for _, stock in frame.groupby('ts_code', sort=True):
                if not stock.strict12_proxy.any():
                    continue
                for mode in MODES:
                    hits, setups = confirmed_entries(stock, calendar, mode=mode)
                    counts[mode]['raw_setups'] += len(setups)
                    counts[mode]['confirmed'] += int(setups.formed_confirmation.sum())
                    counts[mode]['no_signal'] += int((~setups.formed_confirmation).sum())
                    counts[mode]['incomplete_window'] += int(setups.window_incomplete_at_cutoff.sum())
                    occurrences.append(hits.loc[hits.hit].assign(mode=mode))
                    preparations.append(setups)
            for label, tables, registry in (('occurrences', occurrences, 'occurrence_parts'), ('setups', preparations, 'setup_parts')):
                if tables:
                    table = pd.concat(tables, ignore_index=True)
                    target = output / f'{label}-{number:04d}.parquet'
                    table.to_parquet(target, index=False)
                    manifest[registry].append(dict(path=target.name, rows=len(table), sha256=sha256_file(target)))
            manifest['counts'] = counts
            _write_json(output / 'manifest.json', manifest)
            if (number + 1) % 10 == 0:
                print(json.dumps(dict(parts=number + 1, counts=counts)), flush=True)
        assert manifest['quote_rows'] == 7570683
        assert all(c['raw_setups'] == 2797 and c['confirmed'] + c['no_signal'] == 2797 for c in counts.values())
        manifest['raw_setups'] = 2797
        rows = [dict(mode=mode, **c, coverage=c['confirmed'] / c['raw_setups']) for mode, c in counts.items()]
        pd.DataFrame(rows).to_csv(output / 'coverage.csv', index=False)
        verify_baseline()
        for p, h in ids.items():
            assert sha256_file(p) == h, p
        manifest.update(status='complete', phase='label_free_complete', elapsed_seconds=time.monotonic() - start,
            artifacts={str(p.relative_to(output)): sha256_file(p) for p in output.rglob('*') if p.is_file() and p.name != 'manifest.json'})
        _write_json(output / 'manifest.json', manifest)
        print(pd.DataFrame(rows).to_string(index=False), flush=True)
    except Exception as exc:
        manifest.update(status='failed', error=f'{type(exc).__name__}: {exc}')
        _write_json(output / 'manifest.json', manifest)
        raise


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--output', type=Path, default=OUTPUT / 'strict12-confirm-inputs-v1')
    run(parser.parse_args().output)
