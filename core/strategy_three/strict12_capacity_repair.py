"""Full capacity rerun after the disclosed sub-lot intent correction."""
import argparse
import json
import math
from pathlib import Path
import time

import pandas as pd

from core.strategy_three.calendar_study import export_account
from core.strategy_three.strict12_account_v2 import Strict12AccountV2
from core.strategy_three.strict12_baseline import verify_baseline
from core.strategy_three.strict12_capacity import account_specs
from core.strategy_three.strict12_capacity_study import freeze, analyze
from core.strategy_three.study import OUTPUT
from core.strategy_two.inputs import ROOT, _write_json, sha256_file


def make_account(spec, calendar, actions=None):
    n = spec['max_positions']
    if n not in (10, 30, 100) or not math.isclose(spec['weight'], 1 / n, rel_tol=0, abs_tol=1e-15):
        raise ValueError('unregistered capacity/weight')
    if spec['bp'] not in (10, 20):
        raise ValueError('unregistered cost')
    return Strict12AccountV2(calendar, spec['entry'], spec['policy'], actions=actions,
        initial_capital=1e6, max_positions=n, weight=spec['weight'], slippage=spec['bp'] / 10000)


def run(output):
    output = Path(output).resolve()
    if output.exists():
        raise FileExistsError('fresh repair output required')
    output.mkdir(parents=True)
    start = time.monotonic()
    m = dict(status='running', phase='inputs', baseline_id='strategy03.strict12.v1',
        entry_rules_changed=False, full_cost_resimulation_20bp=True, initial_capital=1e6,
        account_specs=account_specs(), historical_exploratory=True, goal_complete=False,
        production_changed=False, primary_capacity=30, diagnostic_capacity=100,
        bootstrap=dict(samples=10000, block=60, seed=20261027, family=34),
        repair='unsent partial smaller than one lot is cancelled at next open',
        accounts_recomputed=True, input_features_recomputed=False)
    _write_json(output / 'manifest.json', m)
    try:
        calendar = freeze(output, m)
        # Seal the complete corrected implementation identity before instantiating
        # any funded account or calculating new outcomes. Old source stays frozen.
        for p in (Path(__file__), Path(__file__).with_name('strict12_account_v2.py'),
                  OUTPUT / 'STRICT12-CAPACITY-REPAIR.md', OUTPUT / 'strict12-capacity-v1/manifest.json',
                  OUTPUT / 'verify_strict12_capacity.py'):
            m['source_identities'][str(p)] = sha256_file(p)
        _write_json(output / 'input-freeze.json', dict(source_identities=m['source_identities'],
            input_parts=m['input_parts'], account_specs=account_specs(), outcomes_read=False,
            inputs_recomputed=False, repair_disclosed_after_v1_outcomes=True))
        m.update(input_freeze_sha256=sha256_file(output / 'input-freeze.json'), phase='accounts')
        _write_json(output / 'manifest.json', m)
        actions = pd.read_parquet(ROOT / 'data/strategy_three/2026-10-25-b1-v1/actions.parquet')
        accounts = {s['name']: make_account(s, calendar, actions) for s in account_specs()}
        for part in m['input_parts']:
            frame = pd.read_parquet(part['path'])
            frame['trade_date'] = pd.to_datetime(frame.trade_date).dt.date
            for day, group in frame.groupby('trade_date', sort=True):
                bars = group.set_index('ts_code', drop=False)
                for account in accounts.values():
                    account.step(day, bars)
            print(json.dumps(dict(year=day.year, elapsed=round(time.monotonic() - start, 1))), flush=True)
        for name, account in accounts.items():
            export_account(account, output / name)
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
    parser.add_argument('--output', type=Path, default=OUTPUT / 'strict12-capacity-v2')
    run(parser.parse_args().output)
