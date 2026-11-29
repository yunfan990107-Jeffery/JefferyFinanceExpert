"""Two common D23 event queues; labels never change entries or exits."""
from datetime import date
from pathlib import Path
import time

import numpy as np
import pandas as pd

from core.strategy_resonance.inputs import OUTPUT, SNAPSHOT, read_json, verify_ids
from core.strategy_resonance.events import stock_queue
from core.strategy_resonance.labels import HYPOTHESES
from core.strategy_resonance.analysis import match_controls, block_interval, testing_family, FEATURES
from core.strategy_two.inputs import _write_json, sha256_file


def analyze(events, states, calendar, output):
    labels = states.rename(columns={'trade_date': 'signal_date'})
    events = events.merge(labels, on=['ts_code', 'signal_date'], validate='many_to_one')
    summaries, comparisons, matches = [], [], []
    for bp in (10, 20):
        group = events.loc[events.slippage_bp.eq(bp)]
        closed = group.loc[group.status.eq('closed')]
        for h in HYPOTHESES:
            for name, mask in [('true', closed[h].eq(True).fillna(False)),
                               ('false', closed[h].eq(False).fillna(False)), ('unknown', closed[h].isna())]:
                part = closed.loc[mask]
                v = part.net_return
                summaries.append(dict(hypothesis=h, slippage_bp=bp, state=name, closed=len(part),
                    dates=part.signal_date.nunique(), win_rate=float(v.gt(0).mean()), mean=float(v.mean()),
                    median=float(v.median()), p05=float(v.quantile(.05)),
                    profit_factor=float(v[v>0].sum()/-v[v<0].sum()) if v.lt(0).any() else np.nan))
            # Matching is selected BEFORE looking at status or return values.
            selected = match_controls(group, h)
            evaluable = []
            lookup = group.set_index(['ts_code', 'signal_date'])
            for (target, day), controls in selected.groupby(['target_code', 'signal_date']):
                a = lookup.loc[(target, day)]
                b = lookup.loc[[(c, day) for c in controls.control_code]]
                if a.status != 'closed' or not b.status.eq('closed').all():
                    continue
                w = controls.weight.to_numpy()
                evaluable.append(dict(target_code=target, signal_date=day,
                    mean=a.net_return-float(np.dot(w, b.net_return)),
                    win=float(a.net_return>0)-float(np.dot(w, b.net_return.gt(0)))))
            match = pd.DataFrame(evaluable, columns=['target_code', 'signal_date', 'mean', 'win'])
            selected.assign(hypothesis=h, slippage_bp=bp).to_parquet(output/f'controls-{h}-{bp}.parquet', index=False)
            match.assign(hypothesis=h, slippage_bp=bp).to_csv(output/f'paired-{h}-{bp}.csv', index=False)
            for metric in ('mean', 'win'):
                stats = block_interval(match[metric].to_numpy(), list(match.signal_date), calendar)
                comparisons.append(dict(hypothesis=h, slippage_bp=bp, metric=metric,
                    matched=len(match), matched_dates=match.signal_date.nunique(), **stats))
    summary, comp = pd.DataFrame(summaries), pd.DataFrame(comparisons)
    old = pd.read_csv('research/backtests/2026-10-24-double5-brick/run-v2/account_intervals.csv')
    family = testing_family(old, comp)
    comp['test_id'] = comp.hypothesis+'_'+comp.slippage_bp.astype(str)+'_'+comp.metric
    comp = comp.merge(family[['test_id', 'holm40']], on='test_id', validate='one_to_one')
    summary.to_csv(output/'event_summary.csv', index=False)
    comp.to_csv(output/'comparisons.csv', index=False)
    family.to_csv(output/'testing_family.csv', index=False)
    events.to_parquet(output/'all_events_labeled.parquet', index=False)


def run(output=OUTPUT/'events-v1'):
    output = Path(output)
    if output.exists():
        raise FileExistsError('fresh event output required')
    census = OUTPUT/'census-v1'
    m = read_json(census/'manifest.json')
    valid = read_json(OUTPUT/'CENSUS-VALIDATION.json')
    assert valid['status'] == 'passed' and valid['run_manifest_sha256'] == sha256_file(census/'manifest.json')
    verify_ids(m['source_identities'])
    for p, h in m['artifacts'].items():
        assert sha256_file(census/p) == h
    baseline = read_json(OUTPUT/'baseline-v1/manifest.json')
    assert baseline['status'] == 'complete'
    ids = dict(m['source_identities'])
    for p in [*Path(__file__).parent.glob('*.py'), OUTPUT/'CENSUS-VALIDATION.json',
              OUTPUT/'EXECUTION-NOTES.md', census/'manifest.json', OUTPUT/'baseline-v1/manifest.json']:
        ids[str(p)] = sha256_file(p)
    output.mkdir()
    manifest = dict(status='running', source_identities=ids, parts=[], counts={},
                    production_changed=False, historical_exploratory=True)
    _write_json(output/'manifest.json', manifest)
    start = time.monotonic()
    states = pd.read_parquet(census/'signal_labels.parquet')
    states.trade_date = pd.to_datetime(states.trade_date).dt.date
    bars = pd.read_parquet(SNAPSHOT/'bars.parquet')
    bars.trade_date = pd.to_datetime(bars.trade_date).dt.date
    actions = pd.read_parquet(SNAPSHOT/'actions.parquet')
    action_map = dict(tuple(actions.groupby('ts_code', sort=False)))
    ctx = read_json(SNAPSHOT/'context.json')
    calendar = [date.fromisoformat(d) for d in ctx['calendar']]
    candidates = states.loc[states.market_entry_allowed]
    all_rows, dispositions = [], []
    try:
        for number, (code, stock) in enumerate(bars.groupby('ts_code', sort=True)):
            wanted = candidates.loc[candidates.ts_code.eq(code)]
            if wanted.empty:
                continue
            batch = []
            for bp in (10, 20):
                rows, attempts = stock_queue(stock, wanted, calendar, bp=bp, actions=action_map.get(code))
                batch.extend(rows)
                dispositions.extend(attempts)
            all_rows.extend(batch)
            if (number+1) % 100 == 0:
                path = output/f'events-through-{number:04d}.parquet'
                pd.DataFrame(all_rows).to_parquet(path, index=False)
                manifest['parts'].append(dict(path=path.name, rows=len(all_rows), sha256=sha256_file(path)))
                all_rows = []
                manifest.update(processed_stocks=number+1, elapsed_seconds=time.monotonic()-start)
                _write_json(output/'manifest.json', manifest)
                print('resonance events', number+1, 'stocks', round(manifest['elapsed_seconds'], 1), flush=True)
        path = output/'events-final.parquet'
        pd.DataFrame(all_rows).to_parquet(path, index=False)
        manifest['parts'].append(dict(path=path.name, rows=len(all_rows), sha256=sha256_file(path)))
        attempts = pd.DataFrame(dispositions)
        attempts.to_parquet(output/'event_attempts.parquet', index=False)
        assert len(attempts) == 2*int(states.market_entry_allowed.sum())
        events = pd.concat([pd.read_parquet(output/p['path']) for p in manifest['parts']], ignore_index=True)
        manifest.update(phase='analysis', counts=dict(attempts=len(attempts), events=len(events)))
        _write_json(output/'manifest.json', manifest)
        analyze(events, states, calendar, output)
        verify_ids(ids)
        manifest.update(status='complete', elapsed_seconds=time.monotonic()-start,
            artifacts={p.name: sha256_file(p) for p in output.iterdir() if p.is_file() and p.name != 'manifest.json'})
        _write_json(output/'manifest.json', manifest)
        print('resonance events complete', manifest['counts'], flush=True)
    except Exception as exc:
        manifest.update(status='failed', error=f'{type(exc).__name__}: {exc}')
        _write_json(output/'manifest.json', manifest)
        raise


if __name__ == '__main__':
    run()
