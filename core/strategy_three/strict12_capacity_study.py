"""Bounded capacity diagnosis, not a search over portfolio size or rankings."""
import argparse
from datetime import date
import json
from pathlib import Path
import time

import numpy as np
import pandas as pd

from core.strategy_three.calendar_study import bootstrap, export_account, summarize
from core.strategy_three.strict12_baseline import verify_baseline
from core.strategy_three.strict12_capacity import account_specs, make_account, testing_family
from core.strategy_three.study import OUTPUT
from core.strategy_two.inputs import ROOT, _write_json, sha256_file


REFERENCE = OUTPUT / 'strict12-accounts-v1'


def freeze(output, manifest):
    verify_baseline()
    parent_path = REFERENCE / 'manifest.json'
    parent = json.loads(parent_path.read_text(encoding='utf-8'))
    assert parent['status'] == 'complete' and not parent['entry_rules_changed']
    ids = dict(parent['source_identities'])
    for p, digest in ids.items():
        assert sha256_file(Path(p)) == digest, p
    for p, digest in parent['artifacts'].items():
        assert sha256_file(REFERENCE / p) == digest, p
    validation = OUTPUT / 'STRICT12-ACCOUNT-VALIDATION.json'
    valid = json.loads(validation.read_text(encoding='utf-8'))
    assert valid['status'] == 'passed' and valid['source_manifest_sha256'] == sha256_file(parent_path)
    for path in (parent_path, validation, Path(__file__), Path(__file__).with_name('strict12_capacity.py'),
                 OUTPUT / 'STRICT12-CAPACITY-PROTOCOL.md'):
        ids[str(path)] = sha256_file(path)
    parts = [dict(path=str((REFERENCE / p['path']).resolve()), sha256=p['sha256']) for p in parent['input_parts']]
    manifest.update(source_identities=ids, input_parts=parts, calendar=parent['calendar'])
    _write_json(output / 'input-freeze.json', dict(source_identities=ids, input_parts=parts,
        account_specs=account_specs(), outcomes_read=False, inputs_recomputed=False))
    manifest['input_freeze_sha256'] = sha256_file(output / 'input-freeze.json')
    _write_json(output / 'manifest.json', manifest)
    return [date.fromisoformat(d) for d in parent['calendar']]


def analyze(accounts, output, calendar):
    summary, annual, daily, exposure = [], [], {}, {}
    for name, a in accounts.items():
        row, years, daily[name] = summarize(a, name)
        row.update(signal_days=len({f['signal_date'] for f in a.fills if f['side'] == 'buy'}),
                   empty_days=sum(r['positions'] == 0 for r in a.nav))
        summary.append(row)
        annual.extend(years)
        exposure[name] = row['mean_exposure']
    for row in pd.read_csv(REFERENCE / 'summary.csv').to_dict('records'):
        nav = pd.read_parquet(REFERENCE / row['account'] / 'nav.parquet')
        equity = nav.equity.to_numpy(float)
        daily[row['account']] = equity / np.r_[1e6, equity[:-1]] - 1
        exposure[row['account']] = row['mean_exposure']
    comparisons = []
    years = np.array([d.year for d in calendar])
    for spec in account_specs():
        if spec['entry'] != 'strict12':
            continue
        target = spec['name']
        for kind, control in (
            ('capacity_vs10', f"strict12_{spec['policy']}_{spec['bp']}"),
            ('same_capacity_weekly', f"weekly_risk_{spec['policy']}_n{spec['max_positions']}_{spec['bp']}")):
            delta = daily[target] - daily[control]
            difference = exposure[target] - exposure[control]
            comparisons.append(dict(comparison_id=f'{kind}:{target}', kind=kind, target=target,
                control=control, policy=spec['policy'], bp=spec['bp'], max_positions=spec['max_positions'],
                **bootstrap(delta), exposure_difference=difference,
                approximately_equal_exposure=abs(difference) <= .05,
                worst_leave_one_year_daily=min(float(delta[years != y].mean()) for y in range(2016, 2027))))
    family = testing_family(pd.read_csv(REFERENCE / 'testing-family.csv'), comparisons)
    for row, adjusted in zip(comparisons, family.global_holm34.iloc[18:]):
        row['global_holm34'] = float(adjusted)
    pd.DataFrame(summary).to_csv(output / 'summary.csv', index=False)
    pd.DataFrame(annual).to_csv(output / 'annual.csv', index=False)
    pd.DataFrame(comparisons).to_csv(output / 'comparisons.csv', index=False)
    family.to_csv(output / 'testing-family.csv', index=False)
    lookup = {r['account']: r for r in summary}
    candidates = []
    for n in (30, 100):
        for policy in ('fixed20', 'pure_flight60'):
            main = lookup[f'strict12_{policy}_n{n}_10']
            comp = next(c for c in comparisons if c['kind'] == 'same_capacity_weekly' and
                        c['max_positions'] == n and c['policy'] == policy and c['bp'] == 10)
            checks = dict(absolute=(main['closed_trades'] >= 500 and main['signal_days'] >= 100 and
                (main['win_rate'] or 0) >= .55 and (main['mean_trade'] or 0) >= .02 and
                (main['profit_factor'] or 0) >= 1.5),
                increment=comp['low'] > 0 and comp['global_holm34'] < .05,
                exposure=bool(comp['approximately_equal_exposure']),
                leave=comp['worst_leave_one_year_daily'] > 0)
            checks['costs'] = all(lookup[f'strict12_{policy}_n{n}_{b}']['cagr'] > 0 and
                lookup[f'strict12_{policy}_n{n}_{b}']['cagr'] > lookup[f'weekly_risk_{policy}_n{n}_{b}']['cagr']
                for b in (10, 20))
            candidates.append(dict(max_positions=n, policy=policy, primary=n == 30,
                exploratory_evidence_pass=bool(all(checks.values())),
                production_ready=False, checks={k: bool(v) for k, v in checks.items()}))
    _write_json(output / 'candidate-checks.json', candidates)
    return summary, candidates


def run(output):
    output = Path(output).resolve()
    if output.exists():
        raise FileExistsError('fresh capacity output required')
    output.mkdir(parents=True)
    start = time.monotonic()
    m = dict(status='running', phase='input_freeze', baseline_id='strategy03.strict12.v1',
        entry_rules_changed=False, full_cost_resimulation_20bp=True, initial_capital=1e6,
        account_specs=account_specs(), historical_exploratory=True, goal_complete=False,
        production_changed=False, primary_capacity=30, diagnostic_capacity=100,
        bootstrap=dict(samples=10000, block=60, seed=20261027, family=34))
    _write_json(output / 'manifest.json', m)
    try:
        calendar = freeze(output, m)
        actions = pd.read_parquet(ROOT / 'data/strategy_three/2026-10-25-b1-v1/actions.parquet')
        accounts = {s['name']: make_account(s, calendar, actions) for s in account_specs()}
        m['phase'] = 'accounts'
        _write_json(output / 'manifest.json', m)
        for part in m['input_parts']:
            frame = pd.read_parquet(part['path'])
            frame['trade_date'] = pd.to_datetime(frame.trade_date).dt.date
            for day, g in frame.groupby('trade_date', sort=True):
                bars = g.set_index('ts_code', drop=False)
                for a in accounts.values():
                    a.step(day, bars)
            print(json.dumps(dict(year=day.year, elapsed=round(time.monotonic() - start, 1))), flush=True)
        for name, a in accounts.items():
            export_account(a, output / name)
        summary, checks = analyze(accounts, output, calendar)
        verify_baseline()
        for p, h in m['source_identities'].items():
            assert sha256_file(Path(p)) == h, p
        m.update(status='complete', phase='complete', candidates=checks,
            elapsed_seconds=time.monotonic() - start,
            artifacts={str(p.relative_to(output)): sha256_file(p) for p in output.rglob('*')
                       if p.is_file() and p.name != 'manifest.json'})
        _write_json(output / 'manifest.json', m)
        print(pd.DataFrame(summary).to_string(index=False), flush=True)
    except Exception as exc:
        m.update(status='failed', error=f'{type(exc).__name__}: {exc}')
        _write_json(output / 'manifest.json', m)
        raise


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--output', type=Path, default=OUTPUT / 'strict12-capacity-v1')
    run(parser.parse_args().output)
