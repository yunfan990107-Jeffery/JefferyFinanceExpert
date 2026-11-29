"""Summary-only recovery of frozen successful inputs and 63,676 event rows.

The original failed manifest/code stay intact. Only NumPy truth values become
JSON-native booleans; no threshold, entry, fill, statistic or gate is changed.
"""
import argparse
from datetime import date
import json
from pathlib import Path
from shutil import copy2

import numpy as np
import pandas as pd

from core.strategy_three.calendar_study import bootstrap
from core.strategy_three.perfect_signals import COHORTS, NEW_SIGNALS
from core.strategy_three.perfect_study import POLICIES, CUTOFF
from core.strategy_three.study import metrics
from core.strategy_two.analysis import holm
from core.strategy_two.inputs import sha256_file, _write_json


def encode_checks(checks):
    return json.dumps({key: bool(value) for key, value in checks.items()})


def analyze(events, calendar, output):
    rows, annual = [], []
    for cohort in COHORTS:
        for policy in POLICIES:
            group = events.loc[events.cohort.eq(cohort) & events.policy.eq(policy)]
            row = dict(cohort=cohort, policy=policy, **metrics(group))
            point = group.return_10.where(group.status.eq('closed'), group.mark_return_10).where(~group.status.eq('rejected'), 0.)
            daily = pd.Series(point.to_numpy(), index=group.signal_date).groupby(level=0).mean()
            row['date_equal_return'] = float(daily.mean()) if len(daily) else None
            row['signal_dates'] = len(daily)
            closed = group.loc[group.status.eq('closed')]
            row['worst_leave_one_year_mean'] = min((float(closed.loc[pd.to_datetime(closed.signal_date).dt.year.ne(y), 'return_10'].mean())
                for y in range(2016, 2027)), default=np.nan) if len(closed) else None
            row['es5'] = float(closed.return_10.nsmallest(max(1, int(np.ceil(len(closed) * .05)))).mean()) if len(closed) else None
            positive = 0
            for year in range(2016, 2027):
                part = group.loc[pd.to_datetime(group.signal_date).dt.year.eq(year)]
                result = dict(cohort=cohort, policy=policy, year=year, **metrics(part))
                annual.append(result)
                positive += int(2021 <= year <= 2025 and (result['mean_net_10'] or 0) > 0)
            row['positive_years_2021_2025'] = positive
            row['candidate_pass'] = False
            if cohort in NEW_SIGNALS:
                values = daily.reindex(calendar, fill_value=0.).to_numpy()
                stats = bootstrap(values) if len(daily) >= 2 else dict(mean=0., low=0., high=0., p_value=1.)
                row.update(bootstrap_mean=stats['mean'], ci_low=stats['low'], ci_high=stats['high'], p_value=stats['p_value'])
            rows.append(row)
    family = [r for r in rows if r['cohort'] in NEW_SIGNALS]
    assert len(family) == 12 and 2 / 10001 * 12 < .05
    for row, adjusted in zip(family, holm([r['p_value'] for r in family], family_size=12)):
        row['holm12'] = adjusted
        checks = dict(support=row['closed_trades'] >= 500 and row['signal_days'] >= 100,
            win=(row['win_rate'] or 0) >= .55, mean=(row['mean_net_10'] or 0) >= .02,
            pf=(row['profit_factor'] or 0) >= 1.5, stress=(row['mean_net_20'] or 0) > 0,
            dates=(row['date_equal_return'] or 0) > 0, years=row['positive_years_2021_2025'] >= 4,
            leave=(row['worst_leave_one_year_mean'] or 0) > 0,
            ci=row['ci_low'] > 0, holm=adjusted < .05)
        row['candidate_pass'] = all(checks.values())
        row['gate_checks'] = encode_checks(checks)
    summary = pd.DataFrame(rows)
    summary.to_csv(output / 'summary.csv', index=False)
    pd.DataFrame(annual).to_csv(output / 'annual.csv', index=False)
    pd.DataFrame(family).to_csv(output / 'testing-family.csv', index=False)
    return summary


def run(previous, output):
    previous, output = Path(previous).resolve(), Path(output).resolve()
    if output.exists():
        raise FileExistsError('fresh recovery directory required')
    old = json.loads((previous / 'manifest.json').read_text(encoding='utf-8'))
    assert old['status'] == 'failed' and old['error'] == 'TypeError: Object of type bool is not JSON serializable'
    assert len(old['input_parts']) == len(old['warmup_parts']) == len(old['event_parts']) == 55
    for name, digest in old['source_identities'].items():
        assert sha256_file(Path(name)) == digest, name
    for kind in ('input_parts', 'warmup_parts', 'event_parts'):
        for p in old[kind]:
            assert sha256_file(previous / p['path']) == p['sha256']
    assert sha256_file(previous / 'input-freeze.json') == old['input_freeze_sha256']
    output.mkdir(parents=True)
    events = pd.concat([pd.read_parquet(previous / p['path']) for p in old['event_parts']], ignore_index=True)
    assert len(events) == 63676
    events['signal_date'] = pd.to_datetime(events.signal_date).dt.date
    calendar = [date.fromisoformat(d) for d in old['calendar'] if d <= str(CUTOFF)]
    summary = analyze(events, calendar, output)
    manifest = dict(old)
    manifest.pop('error')
    manifest.update(status='complete', phase='complete', reused_from=str(previous),
        inputs_recomputed=False, events_recomputed=False, event_count=len(events),
        candidate_passes=int(summary.candidate_pass.sum()),
        source_identities={**old['source_identities'], str(previous / 'manifest.json'): sha256_file(previous / 'manifest.json'),
            str(Path(__file__)): sha256_file(Path(__file__))})
    for kind in ('input_parts', 'warmup_parts', 'event_parts'):
        # Absolute immutable reused paths avoid assuming a particular layout.
        manifest[kind] = [dict(p, path=str(previous / p['path'])) for p in old[kind]]
    copy2(previous / 'input-freeze.json', output / 'input-freeze.json')
    manifest['output_hashes'] = {p.name: sha256_file(p) for p in output.glob('*.csv')}
    _write_json(output / 'manifest.json', manifest)
    print(summary[['cohort', 'policy', 'closed_trades', 'win_rate', 'mean_net_10', 'candidate_pass']].to_string(index=False), flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('previous', type=Path)
    parser.add_argument('output', type=Path)
    args = parser.parse_args()
    run(args.previous, args.output)
