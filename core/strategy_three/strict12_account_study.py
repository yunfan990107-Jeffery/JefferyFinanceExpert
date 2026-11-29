"""Eight actual-capital accounts for the frozen twelve-condition baseline."""
import argparse
from datetime import date
import json
from pathlib import Path
import time

import duckdb
import numpy as np
import pandas as pd

from core.strategy_three.calendar_study import checked_parts, export_account, summarize, bootstrap
from core.strategy_three.strict12_account import Strict12Account
from core.strategy_three.strict12_baseline import BASELINE, verify_baseline
from core.strategy_three.study import OUTPUT
from core.strategy_two.analysis import holm
from core.strategy_two.inputs import ROOT, sha256_file, _write_json


def account_specs():
    return [dict(name=f'{entry}_{policy}_{bp}', entry=entry, policy=policy, bp=bp)
        for entry in ('strict12', 'weekly_risk') for policy in ('fixed20', 'pure_flight60') for bp in (10, 20)]


def inputs(output, manifest):
    baseline = verify_baseline()
    parent = ROOT / baseline['reference_run']
    ids = manifest['source_identities']
    pm, signals = checked_parts(parent, 'input_parts', ids)
    qm, quotes = checked_parts(OUTPUT / 'calendar-account-v1', 'input_parts', ids)
    for source in (pm, qm):
        for name, digest in source['source_identities'].items():
            assert sha256_file(Path(name)) == digest, name
            ids[name] = digest
    for p in [BASELINE, Path(__file__), Path(__file__).with_name('strict12_account.py'),
        Path(__file__).with_name('strict12_baseline.py'), Path(__file__).with_name('calendar_account.py'),
        Path(__file__).with_name('calendar_study.py'), OUTPUT / 'STRICT12-ACCOUNT-PROTOCOL.md',
        OUTPUT / 'strict12-peers-v1/testing-family.csv']:
        ids[str(p)] = sha256_file(p)
    con = duckdb.connect()
    con.execute('SET threads=4')
    con.execute("SET memory_limit='3GB'")
    con.read_parquet(quotes).create_view('q')
    con.read_parquet(signals).create_view('s')
    try:
        con.execute('''CREATE TEMP TABLE joined AS SELECT
            q.* EXCLUDE(cash_hit,strict_four,legacy_v2),s.strict12_proxy,s.c12_risk
            FROM q JOIN s USING(ts_code,trade_date)''')
        count, unique = con.execute('SELECT count(*),count(DISTINCT (ts_code,trade_date)) FROM joined').fetchone()
        assert count == unique == 7_570_683
        assert con.execute('''SELECT count(*) FROM joined WHERE strict12_proxy IS NULL
            OR c12_risk IS NULL OR (strict12_proxy AND NOT c12_risk)''').fetchone()[0] == 0
        assert con.execute("SELECT count(*) FROM joined WHERE strict12_proxy AND trade_date<=DATE '2026-07-03'").fetchone()[0] == 2797
        calendar = [d.date() if hasattr(d, 'date') else d for d, in con.execute('SELECT DISTINCT trade_date FROM joined ORDER BY trade_date').fetchall()]
        assert list(map(str, calendar)) == pm['calendar']
        folder = output / 'inputs'
        folder.mkdir()
        parts = []
        for year in range(2016, 2027):
            path = folder / f'{year}.parquet'
            con.sql(f'SELECT * FROM joined WHERE year(trade_date)={year} ORDER BY trade_date,ts_code').write_parquet(str(path), compression='zstd')
            parts.append(dict(path=str(path.relative_to(output)), sha256=sha256_file(path)))
    finally:
        con.close()
    manifest.update(input_parts=parts, calendar=list(map(str, calendar)))
    _write_json(output / 'input-freeze.json', dict(source_identities=ids, input_parts=parts,
        account_specs=account_specs(), outcomes_read=False))
    manifest.update(input_freeze_sha256=sha256_file(output / 'input-freeze.json'), phase='accounts')
    _write_json(output / 'manifest.json', manifest)
    return calendar


def analyze(accounts, output):
    summary, annual, daily = [], [], {}
    for name, account in accounts.items():
        row, years, daily[name] = summarize(account, name)
        row['signal_days'] = len({f['signal_date'] for f in account.fills if f['side'] == 'buy'})
        row['empty_days'] = sum(r['positions'] == 0 for r in account.nav)
        summary.append(row)
        annual.extend(years)
    calendar = np.array(next(iter(accounts.values())).calendar)
    comparisons = []
    for policy in ('fixed20', 'pure_flight60'):
        for bp in (10, 20):
            target, control = f'strict12_{policy}_{bp}', f'weekly_risk_{policy}_{bp}'
            delta = daily[target] - daily[control]
            row = dict(target=target, control=control, policy=policy, bp=bp, **bootstrap(delta))
            row['worst_leave_one_year_daily'] = min(float(delta[np.array([d.year != y for d in calendar])].mean()) for y in range(2016, 2027))
            row['exposure_difference'] = float(np.mean([r['exposure'] for r in accounts[target].nav])) - float(np.mean([r['exposure'] for r in accounts[control].nav]))
            row['approximately_equal_exposure'] = abs(row['exposure_difference']) <= .05
            comparisons.append(row)
    previous = pd.read_csv(OUTPUT / 'strict12-peers-v1/testing-family.csv')[['cohort', 'policy', 'p_value']]
    assert len(previous) == 14 and 2 / 10001 * 18 < .05
    family = previous.to_dict('records') + [dict(cohort='strict12_capital', policy=r['target'], p_value=r['p_value']) for r in comparisons]
    adjusted = holm([r['p_value'] for r in family], family_size=18)
    for row, value in zip(family, adjusted):
        row['global_holm18'] = float(value)
    for row, value, local in zip(comparisons, adjusted[-4:], holm([r['p_value'] for r in comparisons], family_size=4)):
        row.update(global_holm18=float(value), local_holm4=float(local))
    lookup = {r['account']: r for r in summary}
    candidates = []
    for policy in ('fixed20', 'pure_flight60'):
        main = next(r for r in comparisons if r['policy'] == policy and r['bp'] == 10)
        checks = dict(costs_positive=True, both_costs_beat_weekly=True,
            interval=main['low'] > 0 and main['global_holm18'] < .05,
            leave=main['worst_leave_one_year_daily'] > 0,
            exposure=bool(main['approximately_equal_exposure']))
        for bp in (10, 20):
            target, peer = lookup[f'strict12_{policy}_{bp}'], lookup[f'weekly_risk_{policy}_{bp}']
            checks['costs_positive'] &= target['cagr'] > 0
            checks['both_costs_beat_weekly'] &= target['cagr'] > peer['cagr']
        absolute = lookup[f'strict12_{policy}_10']
        candidate = (all(checks.values()) and absolute['closed_trades'] >= 500 and absolute['signal_days'] >= 100
                     and (absolute['win_rate'] or 0) >= .55 and (absolute['mean_trade'] or 0) >= .02
                     and (absolute['profit_factor'] or 0) >= 1.5)
        candidates.append(dict(policy=policy, account_evidence_pass=bool(all(checks.values())),
            candidate_pass=bool(candidate), checks={k: bool(v) for k, v in checks.items()}))
    pd.DataFrame(summary).to_csv(output / 'summary.csv', index=False)
    pd.DataFrame(annual).to_csv(output / 'annual.csv', index=False)
    pd.DataFrame(comparisons).to_csv(output / 'comparisons.csv', index=False)
    pd.DataFrame(family).to_csv(output / 'testing-family.csv', index=False)
    _write_json(output / 'candidate-checks.json', candidates)
    return summary, candidates


def run(output):
    verify_baseline()
    output = Path(output).resolve()
    if output.exists():
        raise FileExistsError('fresh capital-study output required')
    output.mkdir(parents=True)
    started = time.monotonic()
    m = dict(status='running', phase='inputs', baseline_id='strategy03.strict12.v1',
        entry_rules_changed=False, source_identities={}, full_cost_resimulation_20bp=True,
        initial_capital=1_000_000., max_positions=10, target_weight=.1,
        historical_exploratory=True, goal_complete=False, production_changed=False,
        account_specs=account_specs(), bootstrap=dict(samples=10000, block=60, seed=20261027, family=18))
    _write_json(output / 'manifest.json', m)
    try:
        calendar = inputs(output, m)
        actions = pd.read_parquet(ROOT / 'data/strategy_three/2026-10-25-b1-v1/actions.parquet')
        accounts = {s['name']: Strict12Account(calendar, s['entry'], s['policy'], slippage=s['bp'] / 10000,
            actions=actions, initial_capital=1_000_000., max_positions=10, weight=.1) for s in account_specs()}
        for part in m['input_parts']:
            frame = pd.read_parquet(output / part['path'])
            frame['trade_date'] = pd.to_datetime(frame.trade_date).dt.date
            for day, group in frame.groupby('trade_date', sort=True):
                bars = group.set_index('ts_code', drop=False)
                for account in accounts.values():
                    account.step(day, bars)
            print(json.dumps(dict(year=day.year, elapsed=round(time.monotonic() - started, 1))), flush=True)
        for name, account in accounts.items():
            export_account(account, output / name)
        summary, candidates = analyze(accounts, output)
        verify_baseline()
        for name, digest in m['source_identities'].items():
            assert sha256_file(Path(name)) == digest, name
        m.update(status='complete', phase='complete', accounts=list(accounts), candidates=candidates,
            elapsed_seconds=time.monotonic() - started,
            artifacts={str(p.relative_to(output)): sha256_file(p) for p in output.rglob('*') if p.is_file() and p.name != 'manifest.json'})
        _write_json(output / 'manifest.json', m)
        print(pd.DataFrame(summary).to_string(index=False), flush=True)
    except Exception as exc:
        m.update(status='failed', error=f'{type(exc).__name__}: {exc}')
        _write_json(output / 'manifest.json', m)
        raise


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--output', type=Path, default=OUTPUT / 'strict12-accounts-v1')
    run(parser.parse_args().output)
