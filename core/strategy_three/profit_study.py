"""Six pre-registered profit isolation hypotheses; immutable common entries."""
from pathlib import Path
import argparse
import json
import time

import duckdb
import numpy as np
import pandas as pd

from core.strategy_three.controls import _manifest_parts
from core.strategy_three.exit_audit import audit_event
from core.strategy_three.exit_study import COHORTS, FEATURES, point
from core.strategy_three.profit_rules import POLICIES, ProfitReplay
from core.strategy_three.replay_kernel_v2 import ReplayKernel
from core.strategy_three.study import OUTPUT, metrics
from core.strategy_two.analysis import block_interval, holm
from core.strategy_two.inputs import ROOT, sha256_file, _write_json

KEYS = ['cohort', 'ts_code', 'signal_date']
CONTROLS = ('fixed20', 'fixed60')


def assert_parity(actual, expected):
    """Compare all economic/state fields and nested ledgers, normalizing dates."""
    def normalize(value):
        if isinstance(value, dict):
            return {k: normalize(v) for k, v in value.items()}
        if isinstance(value, (list, tuple, np.ndarray)):
            return [normalize(v) for v in value]
        if pd.isna(value):
            return None
        if isinstance(value, (pd.Timestamp, np.datetime64)) or hasattr(value, 'isoformat'):
            return pd.Timestamp(value).date().isoformat()
        return value
    for key in actual:
        if key in ('cohort', 'fills'):
            continue
        a, b = normalize(actual[key]), normalize(expected[key])
        if isinstance(a, float) and b is not None:
            assert np.isclose(a, b, rtol=0, atol=1e-10), key
        else:
            assert a == b, key


def analyze(events, controls, calendar, previous_family):
    if events.duplicated(KEYS + ['policy']).any():
        raise ValueError('duplicate profit outcome')
    if controls.duplicated(KEYS + ['policy']).any():
        raise ValueError('duplicate common control')
    base_keys = set(map(tuple, events[KEYS].drop_duplicates().to_numpy()))
    expected = {(*key, policy) for key in base_keys for policy in CONTROLS}
    observed = set(map(tuple, controls[KEYS + ['policy']].to_numpy()))
    if observed != expected or len(previous_family) != 22:
        raise ValueError('incomplete common control or prior testing family')
    if set(map(tuple, events[KEYS + ['policy']].to_numpy())) != {
        (*key, policy) for key in base_keys for policy in POLICIES}:
        raise ValueError('incomplete six-policy outcomes')
    data = events.copy()
    control = controls.copy()
    for slip in (10, 20):
        data[f'point_{slip}'] = point(data, slip)
        control[f'point_{slip}'] = point(control, slip)
    for policy, label in (('fixed20', 'h20'), ('fixed60', 'h60')):
        base = control.loc[control.policy.eq(policy), KEYS + ['point_10', 'point_20']].rename(
            columns={f'point_{s}': f'{label}_{s}' for s in (10, 20)})
        data = data.merge(base, on=KEYS, how='left', validate='many_to_one')
    data['increment_10'] = data.point_10 - data.h60_10
    data['increment_20'] = data.point_20 - data.h60_20
    data['increment_vs_h20'] = data.point_10 - data.h20_10
    rows, annual, tests = [], [], previous_family[['cohort', 'policy', 'p_value']].to_dict('records')
    for cohort in COHORTS:
        for policy in (*CONTROLS, *POLICIES):
            is_control = policy in CONTROLS
            frame = control if is_control else data
            group = frame.loc[frame.cohort.eq(cohort) & frame.policy.eq(policy)]
            row = dict(cohort=cohort, policy=policy, **metrics(group))
            row.update(date_equal_net_10=float(group.groupby('signal_date').point_10.mean().mean()),
                       actual_partial_events=int(group.stage_completed.gt(0).sum()),
                       positive_years_2021_2025=0, candidate_pass=False)
            for year in range(2016, 2027):
                part = group.loc[pd.to_datetime(group.signal_date).dt.year.eq(year)]
                item = dict(cohort=cohort, policy=policy, year=year, **metrics(part))
                annual.append(item)
                row['positive_years_2021_2025'] += int(2021 <= year <= 2025 and (item['mean_net_10'] or 0) > 0)
            if not is_control:
                stats = block_interval(group, calendar, seed=20261026)
                clean = group.loc[~(group.ca_approx | group.holding_anomaly | group.unmodeled_action)]
                row.update(delta_vs_h60=stats['mean'], ci_low=stats['low'], ci_high=stats['high'],
                    p_value=stats['p_value'], paired_attempts=stats['n'],
                    delta20_vs_h60=float(group.increment_20.mean()),
                    delta_vs_h20=float(group.increment_vs_h20.mean()),
                    date_equal_delta_vs_h60=float(group.groupby('signal_date').increment_10.mean().mean()),
                    clean_delta_vs_h60=float(clean.increment_10.mean()))
                tests.append({k: row[k] for k in ('cohort', 'policy', 'p_value')})
            rows.append(row)
    adjusted = holm([r['p_value'] for r in tests], family_size=34)
    for record, p in zip(tests, adjusted):
        record['global_holm_34'] = p
    lookup = {(r['cohort'], r['policy']): r['global_holm_34'] for r in tests}
    for row in rows:
        if row['policy'] in CONTROLS:
            continue
        row['global_holm_34'] = lookup[row['cohort'], row['policy']]
        row['candidate_pass'] = bool((row['mean_net_10'] or 0) >= .02 and (row['win_rate'] or 0) >= .5
            and (row['profit_factor'] or 0) >= 1.3 and (row['mean_net_20'] or 0) > 0
            and row['closed_trades'] >= 500 and row['signal_days'] >= 100
            and row['positive_years_2021_2025'] >= 4 and (row['ci_low'] or 0) > 0
            and row['global_holm_34'] < .05 and row['date_equal_net_10'] > 0)
    return pd.DataFrame(rows), pd.DataFrame(annual), data, pd.DataFrame(tests)


def run(output=OUTPUT / 'profit-isolation-v1'):
    previous, stop = OUTPUT / 'exit-v1', OUTPUT / 'stop7-v1'
    output = Path(output).resolve()
    if output.exists():
        raise FileExistsError('fresh output required')
    old = json.loads((previous / 'manifest.json').read_text(encoding='utf-8'))
    stop_manifest = json.loads((stop / 'manifest.json').read_text(encoding='utf-8'))
    assert old['status'] == stop_manifest['status'] == 'complete'
    identities = {**old['source_identities'], **stop_manifest['source_identities']}
    for name, digest in identities.items():
        assert sha256_file(Path(name)) == digest, name
    for root, manifest in ((previous, old), (stop, stop_manifest)):
        for name, digest in manifest['output_hashes'].items():
            assert sha256_file(root / name) == digest, name
        for kind in ('event_parts', 'feature_parts', 'parts'):
            for part in manifest.get(kind, []):
                assert sha256_file(root / part['path']) == part['sha256'], part['path']
    for name in ('profit_study.py', 'profit_rules.py', 'replay_kernel_v2.py', 'exit_audit.py'):
        path = Path(__file__).with_name(name)
        identities[str(path)] = sha256_file(path)
    for path in (OUTPUT / 'PROFIT-ISOLATION-PROTOCOL.md', stop / 'manifest.json',
                 stop / 'global-testing-family.csv'):
        identities[str(path)] = sha256_file(path)
    bundle = Path(old['source_bundle'])
    source = json.loads((bundle / 'manifest.json').read_text(encoding='utf-8'))
    paths = _manifest_parts(bundle, source)
    for name, digest in source['snapshot_hashes'].items():
        assert sha256_file(bundle / name) == digest, name
    calendar = [pd.Timestamp(d).date() for d in old['calendar']]
    cohort = pd.read_parquet(previous / 'cohort.parquet')
    cohort['signal_date'] = pd.to_datetime(cohort.signal_date).dt.date
    tasks = dict(tuple(cohort.groupby('ts_code', sort=False)))
    connection = duckdb.connect()
    try:
        controls = connection.read_parquet([str(previous / p['path']) for p in old['event_parts']]).filter(
            "policy IN ('fixed20','fixed60')").df()
    finally:
        connection.close()
    controls['signal_date'] = pd.to_datetime(controls.signal_date).dt.date
    baseline = {(r['cohort'], r['ts_code'], r['signal_date'], r['policy']): r for r in controls.to_dict('records')}
    actions = pd.read_parquet(bundle / 'actions.parquet')
    action_map = dict(tuple(actions.groupby('ts_code', sort=False)))
    master = pd.read_parquet(bundle / 'master.parquet')
    delist = {r.ts_code: None if pd.isna(r.delist_date) else pd.Timestamp(r.delist_date).date()
              for r in master.itertuples(index=False)}
    output.mkdir(parents=True)
    manifest = dict(status='running', parts=[], source_identities=identities, previous_run=str(previous),
        source_bundle=str(bundle), calendar=old['calendar'], cohort_counts=old['cohort_counts'],
        evaluation_signal_end=old['evaluation_signal_end'], policies=POLICIES, control_policies=CONTROLS,
        primary=dict(cohort='strict_plus_v2', policy='pure_flight60', baseline='fixed60'),
        full_cost_resimulation_20bp=False, historical_exploratory=True, goal_complete=False,
        fixed_entry_attribution_not_portfolio=True, production_changed=False, baseline_parity_events=0,
        independently_audited_events=0, testing_family_size=34)
    _write_json(output / 'input-freeze.json', dict(source_identities=identities,
        cohort_sha256=old['cohort_sha256'], feature_parts=old['feature_parts']))
    manifest['input_freeze_sha256'] = sha256_file(output / 'input-freeze.json')
    _write_json(output / 'manifest.json', manifest)
    started = time.monotonic()
    try:
        for index, path in enumerate(paths):
            frame = pd.read_parquet(path).merge(pd.read_parquet(previous / old['feature_parts'][index]['path']),
                on=['ts_code', 'trade_date'], how='left', validate='one_to_one')
            assert not frame[list(FEATURES)].isna().any().any()
            rows = []
            for code, stock in frame.groupby('ts_code', sort=True):
                if code not in tasks:
                    continue
                kwargs = dict(delist_date=delist.get(code))
                replay = ProfitReplay(stock, calendar, action_map.get(code), **kwargs)
                comparator = ReplayKernel(stock, calendar, action_map.get(code), **kwargs)
                quotes = {calendar[i]: bar for i, bar in replay.bars.items()}
                for task in tasks[code].itertuples(index=False):
                    for policy in CONTROLS:
                        assert_parity(comparator.event_policy(task.signal_date, policy),
                                      baseline[(task.cohort, code, task.signal_date, policy)])
                        manifest['baseline_parity_events'] += 1
                    for policy in POLICIES:
                        event = replay.event_policy(task.signal_date, policy)
                        expected = None if pd.isna(task.entry_date) else pd.Timestamp(task.entry_date).date()
                        assert event['entry_date'] == expected and event['entry_quantity'] == task.entry_quantity
                        audit_event(event, quotes)
                        manifest['independently_audited_events'] += 1
                        rows.append(dict(cohort=task.cohort, **event))
            if rows:
                target = output / f'events-{index:04d}.parquet'
                pd.DataFrame(rows).to_parquet(target, index=False)
                manifest['parts'].append(dict(path=target.name, rows=len(rows), sha256=sha256_file(target)))
            _write_json(output / 'manifest.json', manifest)
            print(json.dumps(dict(phase='profit_isolation', parts=index + 1,
                events=sum(p['rows'] for p in manifest['parts']), seconds=round(time.monotonic() - started, 1))), flush=True)
        events = pd.concat([pd.read_parquet(output / p['path']) for p in manifest['parts']], ignore_index=True)
        assert len(events) == len(cohort) * len(POLICIES)
        events['signal_date'] = pd.to_datetime(events.signal_date).dt.date
        previous_family = pd.read_csv(stop / 'global-testing-family.csv')
        summary, annual, paired, family = analyze(events, controls,
            [d for d in calendar if str(d) <= old['evaluation_signal_end']], previous_family)
        summary.to_csv(output / 'summary.csv', index=False)
        annual.to_csv(output / 'annual.csv', index=False)
        family.to_csv(output / 'global-testing-family.csv', index=False)
        paired.to_parquet(output / 'paired-events.parquet', index=False)
        main = paired.loc[paired.cohort.eq('strict_plus_v2')]
        cases = pd.concat([main.nsmallest(6, 'increment_10'), main.nlargest(6, 'increment_10')])
        cases.drop(columns=['ledger', 'rights']).to_csv(output / 'cases.csv', index=False)
        for name, digest in identities.items():
            assert sha256_file(Path(name)) == digest, name
        names = ('summary.csv', 'annual.csv', 'paired-events.parquet', 'global-testing-family.csv', 'cases.csv')
        manifest.update(status='complete', elapsed_seconds=round(time.monotonic() - started, 3),
            event_count=len(events), candidate_passes=int(summary.candidate_pass.sum()),
            output_hashes={n: sha256_file(output / n) for n in names})
        _write_json(output / 'manifest.json', manifest)
        return manifest
    except Exception as error:
        manifest.update(status='failed', error=f'{type(error).__name__}: {error}')
        _write_json(output / 'manifest.json', manifest)
        raise


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, default=OUTPUT / 'profit-isolation-v1')
    args = parser.parse_args()
    result = run(args.output)
    print(json.dumps({k: result[k] for k in ('status', 'event_count', 'candidate_passes', 'elapsed_seconds')}), flush=True)
