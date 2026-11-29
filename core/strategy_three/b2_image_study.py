"""Pre-registered first-entry event study of image B2; no add-on positions."""
import argparse
from datetime import date
import json
from pathlib import Path
import time

import numpy as np
import pandas as pd

from core.quant.engine.costs import CostModel
from core.strategy_three.calendar_study import bootstrap
from core.strategy_three.profit_rules import ProfitReplay
from core.strategy_three.replay_kernel_v2 import ReplayKernel
from core.strategy_three.stall4_audit import audit_actual_event
from core.strategy_three.strict12_baseline import verify_baseline
from core.strategy_three.study import OUTPUT, metrics
from core.strategy_two.analysis import holm
from core.strategy_two.costs import HistoricalCostSchedule
from core.strategy_two.inputs import ROOT, _write_json, sha256_file

INPUTS = OUTPUT / 'b2-image-inputs-v1'
PREVIOUS = OUTPUT / 'strict12-confirm-peers-v2'
BRANCHES = (('fixed20', 10), ('fixed20', 20), ('pure_flight60', 10), ('pure_flight60', 20))


def image_replay(stock, calendar, actions=None, *, policy, bp, delist_date=None):
    if (policy, bp) not in BRANCHES:
        raise ValueError('unregistered image B2 branch')
    cls = ReplayKernel if policy == 'fixed20' else ProfitReplay
    engine = cls(stock, calendar, actions, delist_date=delist_date)
    engine.schedule = HistoricalCostSchedule(CostModel(slippage_rate=bp / 10000))
    return engine


def testing_family(previous, comparisons):
    if len(previous) != 46 or len(comparisons) != 4:
        raise ValueError('expected prior46 and new4 tests')
    cols = ['cohort', 'policy', 'p_value']
    extra = pd.DataFrame([dict(cohort='b2.image.v1', policy=c['comparison_id'], p_value=c['p_value']) for c in comparisons])
    result = pd.concat([previous[cols], extra], ignore_index=True)
    result['global_holm50'] = holm(result.p_value.tolist(), family_size=50)
    return result


def freeze(output, m):
    verify_baseline()
    im = json.loads((INPUTS / 'manifest.json').read_text(encoding='utf-8'))
    assert im['status'] == 'complete' and not im['new_economic_outcomes_computed']
    valid_path = OUTPUT / 'B2-IMAGE-INPUT-VALIDATION.json'
    valid = json.loads(valid_path.read_text(encoding='utf-8'))
    verifier = OUTPUT / 'verify_b2_image_inputs.py'
    assert valid['status'] == 'passed' and valid['run_manifest_sha256'] == sha256_file(INPUTS / 'manifest.json')
    assert valid['verifier_sha256'] == sha256_file(verifier)
    ids = dict(im['source_identities'])
    for p, h in ids.items():
        assert sha256_file(p) == h, p
    for name, h in im['artifacts'].items():
        assert sha256_file(INPUTS / name) == h, name
        ids[str(INPUTS / name)] = h
    pm = json.loads((PREVIOUS / 'manifest.json').read_text(encoding='utf-8'))
    pv_path = OUTPUT / 'STRICT12-CONFIRM-PEER-VALIDATION.json'
    pv = json.loads(pv_path.read_text(encoding='utf-8'))
    assert pm['status'] == 'complete' and pv['status'] == 'passed'
    assert pv['run_manifest_sha256'] == sha256_file(PREVIOUS / 'manifest.json')
    for p in (INPUTS / 'manifest.json', valid_path, verifier, PREVIOUS / 'manifest.json',
              pv_path, PREVIOUS / 'testing-family.csv', Path(__file__), OUTPUT / 'B2-IMAGE-PROTOCOL.md'):
        ids[str(p)] = sha256_file(p)
    m.update(source_identities=ids, calendar=im['calendar'], quote_parts=im['quote_parts'],
        exit_parts=im['exit_parts'], occurrence_parts=im['occurrence_parts'], raw_signals=im['counts']['signals'], event_parts=[])
    _write_json(output / 'input-freeze.json', dict(source_identities=ids, registered_branches=BRANCHES,
        raw_signals=m['raw_signals'], new_economic_outcomes_read=False))
    m['input_freeze_sha256'] = sha256_file(output / 'input-freeze.json')
    _write_json(output / 'manifest.json', m)


def compute(output, m):
    calendar = [date.fromisoformat(d) for d in m['calendar']]
    indices = {d: i for i, d in enumerate(calendar)}
    bundle = ROOT / 'data/strategy_three/2026-10-25-b1-v1'
    actions = dict(tuple(pd.read_parquet(bundle / 'actions.parquet').groupby('ts_code', sort=False)))
    master = pd.read_parquet(bundle / 'master.parquet')
    delists = {r.ts_code: None if pd.isna(r.delist_date) else pd.Timestamp(r.delist_date).date() for r in master.itertuples()}
    attempts, events = [], []
    for number, qp in enumerate(m['quote_parts']):
        candidates = pd.read_parquet(INPUTS / m['occurrence_parts'][number]['path'])[['ts_code', 'trade_date']]
        candidates['trade_date'] = pd.to_datetime(candidates.trade_date).dt.date
        by_code = dict(tuple(candidates.groupby('ts_code', sort=False)))
        frame, exits = pd.read_parquet(qp), pd.read_parquet(m['exit_parts'][number])
        for f in (frame, exits):
            f['trade_date'] = pd.to_datetime(f.trade_date).dt.date
        frame = frame.merge(exits, on=['ts_code', 'trade_date'], validate='one_to_one')
        rows = []
        for code, stock in frame.groupby('ts_code', sort=True):
            if code not in by_code:
                continue
            for policy, bp in BRANCHES:
                engine = image_replay(stock, calendar, actions.get(code), policy=policy, bp=bp, delist_date=delists.get(code))
                quotes = {calendar[i]: b for i, b in engine.bars.items()}
                busy = -1
                for day in by_code[code].sort_values('trade_date').trade_date:
                    record = dict(policy=policy, bp=bp, ts_code=code, signal_date=day)
                    if indices[day] < busy:
                        attempts.append(dict(record, disposition='held_skip'))
                        continue
                    e = engine.event_policy(day, policy)
                    audit_actual_event(e, bp, quotes)
                    rows.append(dict(bp=bp, **e))
                    attempts.append(dict(record, disposition=e['status']))
                    if e['entry_date'] is not None:
                        busy = e['exit_index'] if e['exit_index'] is not None else len(calendar)
        if rows:
            path = output / f'events-{number:04d}.parquet'
            table = pd.DataFrame(rows)
            table.to_parquet(path, index=False)
            m['event_parts'].append(dict(path=path.name, rows=len(rows), sha256=sha256_file(path)))
            events.append(table)
        _write_json(output / 'manifest.json', m)
        if (number + 1) % 10 == 0:
            print(json.dumps(dict(phase='image_b2_events', parts=number + 1,
                events=sum(len(f) for f in events))), flush=True)
    attempts = pd.DataFrame(attempts)
    assert len(attempts) == m['raw_signals'] * 4
    attempts.to_parquet(output / 'attempts.parquet', index=False)
    return pd.concat(events, ignore_index=True), attempts, calendar


def analyze(events, attempts, calendar, output):
    rows, annual, comparisons = [], [], []
    for policy, bp in BRANCHES:
        g = events.loc[events.policy.eq(policy) & events.bp.eq(bp)]
        a = attempts.loc[attempts.policy.eq(policy) & attempts.bp.eq(bp)]
        row = dict(policy=policy, bp=bp, **metrics(g))
        row['mean_actual'] = row.pop('mean_net_10')
        row['same_fill_pressure'] = row.pop('mean_net_20')
        row.update(raw_signals=len(a), held_skips=int(a.disposition.eq('held_skip').sum()))
        points = g.return_10.where(g.status.eq('closed'), g.mark_return_10).where(~g.status.eq('rejected'), 0.)
        daily = pd.Series(points.to_numpy(float), index=g.signal_date).groupby(level=0).mean()
        row['date_equal_return'] = float(daily.mean())
        closed = g.loc[g.status.eq('closed')]
        ret = closed.return_10
        row['es5'] = float(ret.nsmallest(max(1, int(np.ceil(len(ret) * .05)))).mean())
        row['without_largest_event_mean'] = float(ret.drop(ret.idxmax()).mean()) if len(ret) > 1 else None
        row['without_2024_2025_mean'] = float(ret.loc[~pd.to_datetime(closed.signal_date).dt.year.isin([2024, 2025])].mean())
        row['worst_leave_one_year_mean'] = min(float(ret.loc[pd.to_datetime(closed.signal_date).dt.year.ne(y)].mean()) for y in range(2016, 2027))
        row['positive_years_2021_2025'] = 0
        for y in range(2016, 2027):
            f = g.loc[pd.to_datetime(g.signal_date).dt.year.eq(y)]
            r = dict(policy=policy, bp=bp, year=y, **metrics(f))
            r['mean_actual'] = r.pop('mean_net_10')
            annual.append(r)
            row['positive_years_2021_2025'] += int(2021 <= y <= 2025 and r['mean_actual'] is not None and r['mean_actual'] > 0)
        stats = bootstrap(daily.reindex([d for d in calendar if d <= date(2026, 7, 3)], fill_value=0.).to_numpy(float))
        comparisons.append(dict(comparison_id=f'{policy}_{bp}', policy=policy, bp=bp, **stats))
        rows.append(row)
    family = testing_family(pd.read_csv(PREVIOUS / 'testing-family.csv'), comparisons)
    for r, c, adj in zip(rows, comparisons, family.global_holm50.iloc[46:]):
        r.update(ci_low=c['low'], ci_high=c['high'], p_value=c['p_value'], global_holm50=float(adj))
        c['global_holm50'] = float(adj)
        stress = next(x for x in rows if x['policy'] == r['policy'] and x['bp'] == 20)
        primary = next(x for x in comparisons if x['policy'] == r['policy'] and x['bp'] == 10)
        primary_adj = float(family.loc[family.policy.eq(primary['comparison_id']), 'global_holm50'].iloc[-1])
        checks = dict(support=r['closed_trades'] >= 500 and r['signal_days'] >= 100,
            win=(r['win_rate'] or 0) >= .55, mean=(r['mean_actual'] or 0) >= .02,
            pf=(r['profit_factor'] or 0) >= 1.5, stress=(stress['mean_actual'] or 0) > 0,
            dates=r['date_equal_return'] > 0, years=r['positive_years_2021_2025'] >= 4,
            leave=r['worst_leave_one_year_mean'] > 0, ci=primary['low'] > 0, holm=primary_adj < .05)
        r['gate_checks'] = json.dumps({k: bool(v) for k, v in checks.items()})
        r['candidate_pass'] = bool(all(checks.values()))
    for name, values in (('summary', rows), ('annual', annual), ('comparisons', comparisons)):
        pd.DataFrame(values).to_csv(output / f'{name}.csv', index=False)
    family.to_csv(output / 'testing-family.csv', index=False)
    return rows


def run(output):
    output = Path(output).resolve()
    if output.exists():
        raise FileExistsError('fresh image B2 event output required')
    output.mkdir(parents=True)
    start = time.monotonic()
    m = dict(status='running', phase='freeze', strategy_id='b2.image.v1', full_cost_resimulation_20bp=True,
        production_changed=False, old_baselines_changed=False, historical_exploratory=True, goal_complete=False)
    _write_json(output / 'manifest.json', m)
    try:
        freeze(output, m)
        m['phase'] = 'events'
        events, attempts, calendar = compute(output, m)
        rows = analyze(events, attempts, calendar, output)
        verify_baseline()
        for p, h in m['source_identities'].items():
            assert sha256_file(p) == h, p
        m.update(status='complete', phase='complete', elapsed_seconds=time.monotonic() - start,
            candidate_passes=sum(r['candidate_pass'] for r in rows),
            artifacts={p.name: sha256_file(p) for p in output.iterdir() if p.is_file() and p.name != 'manifest.json'})
        _write_json(output / 'manifest.json', m)
        print(pd.DataFrame(rows)[['policy','bp','raw_signals','held_skips','closed_trades','win_rate','mean_actual','profit_factor','candidate_pass']].to_string(index=False), flush=True)
    except Exception as exc:
        m.update(status='failed', error=f'{type(exc).__name__}: {exc}')
        _write_json(output / 'manifest.json', m)
        raise


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--output', type=Path, default=OUTPUT / 'b2-image-events-v1')
    run(parser.parse_args().output)
