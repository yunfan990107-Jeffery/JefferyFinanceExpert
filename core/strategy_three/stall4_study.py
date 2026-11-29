"""One pre-registered stall4 hypothesis: raw cache, two queues, actual costs."""
import argparse
from datetime import date
import json
from pathlib import Path
import time

import numpy as np
import pandas as pd

from core.quant.engine.costs import CostModel
from core.strategy_three.calendar_study import bootstrap
from core.strategy_three.profit_study import assert_parity
from core.strategy_three.stall4 import POLICIES, Stall4Replay, select_operational
from core.strategy_three.stall4_audit import audit_actual_event
from core.strategy_three.strict12_baseline import verify_baseline
from core.strategy_three.study import OUTPUT, metrics
from core.strategy_two.analysis import holm
from core.strategy_two.costs import HistoricalCostSchedule
from core.strategy_two.inputs import ROOT, _write_json, sha256_file

KEYS = ['ts_code', 'signal_date', 'policy', 'bp']


def testing_family(previous, comparisons):
    if len(previous) != 34 or len(comparisons) != 4:
        raise ValueError('expected prior 34 plus new 4 tests')
    cols = ['cohort', 'policy', 'p_value']
    added = pd.DataFrame([dict(cohort='strict12_stall4', policy=r['comparison_id'], p_value=r['p_value']) for r in comparisons])
    family = pd.concat([previous[cols], added], ignore_index=True)
    family['global_holm38'] = holm(family.p_value.tolist(), family_size=38)
    return family


def freeze(output, manifest):
    baseline = verify_baseline()
    parent_path = ROOT / baseline['reference_run'] / 'manifest.json'
    parent = json.loads(parent_path.read_text(encoding='utf-8'))
    assert parent['status'] == 'complete'
    ids = dict(parent['source_identities'])
    for p, h in ids.items():
        assert sha256_file(p) == h, p
    for part in parent['input_parts'] + parent['event_parts']:
        assert sha256_file(part['path']) == part['sha256']
        ids[part['path']] = part['sha256']
    paths = [Path(__file__), Path(__file__).with_name('stall4.py'), Path(__file__).with_name('stall4_audit.py'),
             parent_path, OUTPUT / 'STRICT12-STALL4-PROTOCOL.md', OUTPUT / 'strict12-capacity-v2/testing-family.csv',
             ROOT.parent / 'ZGFinanaceAgent/docs/少妇战法.md',
             ROOT.parent / 'ZGFinanaceAgent/wiki/cases/案例_光电股份_横盘4天.md']
    for p in paths:
        ids[str(p)] = sha256_file(p)
    references = []
    for p in parent['event_parts']:
        frame = pd.read_parquet(p['path'])
        references.append(frame.loc[frame.cohort.eq('strict12_proxy') & frame.policy.eq('pure_flight60')])
    references = pd.concat(references, ignore_index=True)
    assert len(references) == 2578 and not references.duplicated(['ts_code', 'signal_date']).any()
    references[['ts_code', 'signal_date']].to_parquet(output / 'fixed-entry-links.parquet', index=False)
    manifest.update(source_identities=ids, parent_manifest=str(parent_path),
        calendar=parent['calendar'], signal_parts=parent['input_parts'],
        quote_parts=parent['quote_parts'], exit_parts=parent['exit_parts'],
        fixed_entry_sha256=sha256_file(output / 'fixed-entry-links.parquet'))
    _write_json(output / 'input-freeze.json', dict(source_identities=ids, signal_parts=parent['input_parts'],
        fixed_entry_sha256=manifest['fixed_entry_sha256'], policies=list(POLICIES), costs=[10, 20],
        outcomes_read=False, new_inputs_recomputed=False))
    manifest['input_freeze_sha256'] = sha256_file(output / 'input-freeze.json')
    _write_json(output / 'manifest.json', manifest)
    return parent, references


def compute(output, manifest, parent, references):
    calendar = [date.fromisoformat(d) for d in manifest['calendar']]
    indices = {d: i for i, d in enumerate(calendar)}
    actions = pd.read_parquet(ROOT / 'data/strategy_three/2026-10-25-b1-v1/actions.parquet')
    action_map = dict(tuple(actions.groupby('ts_code', sort=False)))
    master = pd.read_parquet(ROOT / 'data/strategy_three/2026-10-25-b1-v1/master.parquet')
    delisted = {r.ts_code: None if pd.isna(r.delist_date) else pd.Timestamp(r.delist_date).date() for r in master.itertuples()}
    manifest.update(raw_event_parts=[], raw_signals=0, audited_events=0)
    all_events = []
    for number, part in enumerate(manifest['signal_parts']):
        signals = pd.read_parquet(part['path'])
        signals['trade_date'] = pd.to_datetime(signals.trade_date).dt.date
        selected = signals.loc[signals.strict12_proxy & signals.trade_date.le(date(2026, 7, 3)), ['ts_code', 'trade_date']]
        frame, exits = pd.read_parquet(parent['quote_parts'][number]), pd.read_parquet(parent['exit_parts'][number])
        for f in (frame, exits):
            f['trade_date'] = pd.to_datetime(f.trade_date).dt.date
        frame = frame.merge(exits, on=['ts_code', 'trade_date'], validate='one_to_one')
        stock_map = dict(tuple(frame.groupby('ts_code', sort=False)))
        rows = []
        for code, days in selected.groupby('ts_code', sort=True):
            manifest['raw_signals'] += len(days)
            stock = stock_map[code]
            for bp in (10, 20):
                engine = Stall4Replay(stock, calendar, action_map.get(code), delist_date=delisted.get(code))
                engine.schedule = HistoricalCostSchedule(CostModel(slippage_rate=bp / 10000))
                quotes = {calendar[i]: bar for i, bar in engine.bars.items()}
                for day in days.trade_date:
                    for policy in POLICIES:
                        event = engine.event_policy(day, policy)
                        audit_actual_event(event, bp, quotes)
                        manifest['audited_events'] += 1
                        rows.append(dict(bp=bp, **event))
        if rows:
            path = output / f'raw-events-{number:04d}.parquet'
            pd.DataFrame(rows).to_parquet(path, index=False)
            manifest['raw_event_parts'].append(dict(path=path.name, rows=len(rows), sha256=sha256_file(path)))
            all_events.extend(rows)
        _write_json(output / 'manifest.json', manifest)
        if (number + 1) % 10 == 0:
            print(json.dumps(dict(parts=number + 1, raw_events=len(all_events))), flush=True)
    assert manifest['raw_signals'] == 2797 and len(all_events) == 11188
    raw = pd.DataFrame(all_events)
    assert not raw.duplicated(KEYS).any()
    links = []
    for (policy, bp), group in raw.groupby(['policy', 'bp'], sort=True):
        operative = select_operational(group, indices, len(calendar))
        links.append(operative[KEYS].assign(queue='operational'))
        fixed = group.merge(references[['ts_code', 'signal_date']], on=['ts_code', 'signal_date'], validate='one_to_one')
        assert len(fixed) == len(references)
        links.append(fixed[KEYS].assign(queue='fixed_entry'))
        if policy == 'pure_flight60' and bp == 10:
            old = references.set_index(['ts_code', 'signal_date']).to_dict('index')
            assert set(map(tuple, operative[['ts_code', 'signal_date']].to_numpy())) == set(old)
            for event in operative.to_dict('records'):
                actual = {k: v for k, v in event.items() if k != 'bp'}
                assert_parity(actual, old[(event['ts_code'], event['signal_date'])])
    links = pd.concat(links, ignore_index=True)
    links.to_parquet(output / 'selection-links.parquet', index=False)
    return raw, links, calendar


def point(frame):
    return frame.return_10.where(frame.status.eq('closed'), frame.mark_return_10).where(~frame.status.eq('rejected'), 0.)


def analyze(raw, links, calendar, output):
    events = links.merge(raw, on=KEYS, validate='many_to_one')
    rows, annual = [], []
    for (queue, policy, bp), group in events.groupby(['queue', 'policy', 'bp']):
        row = dict(queue=queue, policy=policy, bp=int(bp), **metrics(group))
        row['mean_actual'] = row.pop('mean_net_10')
        row['same_fills_20bp'] = row.pop('mean_net_20')
        date_mean = pd.Series(point(group).to_numpy(), index=group.signal_date).groupby(level=0).mean()
        row['date_equal_return'] = float(date_mean.mean())
        yearly = []
        for year, part in group.groupby(pd.to_datetime(group.signal_date).dt.year):
            a = dict(queue=queue, policy=policy, bp=int(bp), year=int(year), **metrics(part))
            a['mean_actual'] = a.pop('mean_net_10')
            annual.append(a)
            yearly.append(a)
        row['positive_years_2021_2025'] = sum(2021 <= a['year'] <= 2025 and (a['mean_actual'] or 0) > 0 for a in yearly)
        rows.append(row)
    pairs, comparisons = [], []
    for bp in (10, 20):
        fixed = events.loc[events.queue.eq('fixed_entry') & events.bp.eq(bp)]
        base = fixed.loc[fixed.policy.eq('pure_flight60')].copy()
        new = fixed.loc[fixed.policy.eq('stall4_flight60')].copy()
        base['actual_base'], new['actual_stall'] = point(base), point(new)
        pair = base[['ts_code', 'signal_date', 'actual_base', 'exit_date', 'final_exit_reason']].merge(
            new[['ts_code', 'signal_date', 'actual_stall', 'exit_date', 'final_exit_reason']],
            on=['ts_code', 'signal_date'], suffixes=('_base', '_stall'), validate='one_to_one')
        pair['delta'], pair['bp'] = pair.actual_stall - pair.actual_base, bp
        pairs.append(pair)
        d = pair.groupby('signal_date').delta.mean().reindex(calendar, fill_value=0.)
        comparisons.append(dict(comparison_id=f'fixed_delta_{bp}', bp=bp, kind='fixed_delta', **bootstrap(d.to_numpy())))
        op = events.loc[events.queue.eq('operational') & events.bp.eq(bp) & events.policy.eq('stall4_flight60')]
        d = pd.Series(point(op).to_numpy(), index=op.signal_date).groupby(level=0).mean().reindex(calendar, fill_value=0.)
        comparisons.append(dict(comparison_id=f'operational_absolute_{bp}', bp=bp, kind='operational_absolute', **bootstrap(d.to_numpy())))
    family = testing_family(pd.read_csv(OUTPUT / 'strict12-capacity-v2/testing-family.csv'), comparisons)
    for row, adjusted in zip(comparisons, family.global_holm38.iloc[34:]):
        row['global_holm38'] = float(adjusted)
    pd.DataFrame(rows).to_csv(output / 'summary.csv', index=False)
    pd.DataFrame(annual).to_csv(output / 'annual.csv', index=False)
    pd.concat(pairs, ignore_index=True).to_csv(output / 'paired-cases.csv', index=False)
    pd.DataFrame(comparisons).to_csv(output / 'comparisons.csv', index=False)
    family.to_csv(output / 'testing-family.csv', index=False)
    op = [r for r in rows if r['queue'] == 'operational' and r['policy'] == 'stall4_flight60']
    primary = next(c for c in comparisons if c['comparison_id'] == 'fixed_delta_10')
    absolute = all(r['closed_trades'] >= 500 and r['signal_days'] >= 100 and (r['win_rate'] or 0) >= .55
        and (r['mean_actual'] or 0) >= .02 and (r['profit_factor'] or 0) >= 1.5
        and r['positive_years_2021_2025'] >= 4 for r in op)
    checks = dict(absolute=bool(absolute), increment=primary['low'] > 0 and primary['global_holm38'] < .05)
    _write_json(output / 'candidate-checks.json', dict(checks={k: bool(v) for k, v in checks.items()},
        exploratory_candidate=bool(all(checks.values())), production_ready=False))
    return rows


def run(output):
    output = Path(output).resolve()
    if output.exists():
        raise FileExistsError('fresh stall4 output required')
    output.mkdir(parents=True)
    start = time.monotonic()
    manifest = dict(status='running', phase='inputs', baseline_id='strategy03.strict12.v1',
        entry_rules_changed=False, full_cost_resimulation_20bp=True, historical_exploratory=True,
        production_changed=False, goal_complete=False)
    _write_json(output / 'manifest.json', manifest)
    try:
        parent, references = freeze(output, manifest)
        manifest['phase'] = 'raw_events'
        raw, links, calendar = compute(output, manifest, parent, references)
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
    parser.add_argument('--output', type=Path, default=OUTPUT / 'strict12-stall4-v1')
    run(parser.parse_args().output)
