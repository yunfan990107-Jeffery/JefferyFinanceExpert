"""Real next-open entries from frozen confirmations; no preparation-price fills."""
import argparse
from datetime import date
import json
from pathlib import Path
import time

import pandas as pd

from core.quant.engine.costs import CostModel
from core.strategy_three.calendar_study import bootstrap
from core.strategy_three.profit_rules import ProfitReplay
from core.strategy_three.stall4_audit import audit_actual_event
from core.strategy_three.strict12_baseline import verify_baseline
from core.strategy_three.study import OUTPUT, metrics
from core.strategy_two.analysis import holm
from core.strategy_two.costs import HistoricalCostSchedule
from core.strategy_two.inputs import ROOT, _write_json, sha256_file

INPUTS = OUTPUT / 'strict12-confirm-inputs-v1'
REFERENCE = OUTPUT / 'strict12-stall4-v2'
KEYS = ['ts_code', 'signal_date', 'policy', 'bp']


def confirmation_replay(stock, calendar, actions=None, *, bp, delist_date=None):
    if bp not in (10, 20):
        raise ValueError('unregistered cost')
    engine = ProfitReplay(stock, calendar, actions, delist_date=delist_date)
    engine.schedule = HistoricalCostSchedule(CostModel(slippage_rate=bp / 10000))
    return engine


def testing_family(previous, comparisons):
    if len(previous) != 38 or len(comparisons) != 4:
        raise ValueError('expected prior38 and new4 tests')
    cols = ['cohort', 'policy', 'p_value']
    added = pd.DataFrame([dict(cohort='strict12_confirm', policy=c['comparison_id'], p_value=c['p_value']) for c in comparisons])
    result = pd.concat([previous[cols], added], ignore_index=True)
    result['global_holm42'] = holm(result.p_value.tolist(), family_size=42)
    return result


def freeze(output, manifest):
    verify_baseline()
    source_path = INPUTS / 'manifest.json'
    source = json.loads(source_path.read_text(encoding='utf-8'))
    assert source['status'] == 'complete' and not source['new_returns_calculated']
    validation = OUTPUT / 'STRICT12-CONFIRM-INPUT-VALIDATION.json'
    valid = json.loads(validation.read_text(encoding='utf-8'))
    assert valid['status'] == 'passed' and valid['run_manifest_sha256'] == sha256_file(source_path)
    verifier = OUTPUT / 'verify_strict12_confirm_inputs.py'
    assert valid['verifier_sha256'] == sha256_file(verifier)
    old_path = REFERENCE / 'manifest.json'
    old = json.loads(old_path.read_text(encoding='utf-8'))
    assert old['status'] == 'complete'
    ids = {**source['source_identities'], **old['source_identities']}
    for p, h in ids.items():
        assert sha256_file(p) == h, p
    for root, m in ((INPUTS, source), (REFERENCE, old)):
        for p, h in m['artifacts'].items():
            assert sha256_file(root / p) == h, p
            ids[str(root / p)] = h
    for p in (source_path, old_path, validation, verifier, Path(__file__), OUTPUT / 'STRICT12-CONFIRM-PROTOCOL.md'):
        ids[str(p)] = sha256_file(p)
    for part in old['raw_event_parts']:
        assert sha256_file(part['path']) == part['sha256']
        ids[part['path']] = part['sha256']
    parent = json.loads(Path(source['parent_manifest']).read_text(encoding='utf-8'))
    manifest.update(source_identities=ids, input_manifest=str(source_path), reference_manifest=str(old_path),
        calendar=source['calendar'], quote_parts=source['quote_parts'], exit_parts=parent['exit_parts'])
    _write_json(output / 'input-freeze.json', dict(source_identities=ids,
        occurrence_parts=source['occurrence_parts'], modes=['immediate', 'recovery', 'b2_proxy'],
        actual_costs=[10, 20], new_outcomes_read=False))
    manifest['input_freeze_sha256'] = sha256_file(output / 'input-freeze.json')
    _write_json(output / 'manifest.json', manifest)
    return source, old


def compute(output, manifest, source, old):
    calendar = [date.fromisoformat(d) for d in manifest['calendar']]
    indices = {d: i for i, d in enumerate(calendar)}
    raw = pd.concat([pd.read_parquet(p['path']) for p in old['raw_event_parts']], ignore_index=True)
    raw['signal_date'] = pd.to_datetime(raw.signal_date).dt.date
    raw = raw.loc[raw.policy.eq('pure_flight60')]
    links = pd.read_parquet(REFERENCE / 'selection-links.parquet')
    links['signal_date'] = pd.to_datetime(links.signal_date).dt.date
    links = links.loc[links.queue.eq('operational') & links.policy.eq('pure_flight60'), KEYS]
    ref = links.merge(raw, on=KEYS, validate='one_to_one')
    assert len(ref) == 5156
    ref['entry_mode'], ref['setup_date'] = 'immediate', ref.signal_date
    path = output / 'events-reference.parquet'
    ref.to_parquet(path, index=False)
    manifest['event_parts'] = [dict(path=path.name, rows=len(ref), sha256=sha256_file(path))]
    all_events, attempts = [ref], []
    selected = set(map(tuple, links[KEYS].to_numpy()))
    for r in raw.to_dict('records'):
        hit = (r['ts_code'], r['signal_date'], r['policy'], r['bp']) in selected
        attempts.append(dict(entry_mode='immediate', bp=r['bp'], ts_code=r['ts_code'], setup_date=r['signal_date'],
            signal_date=r['signal_date'], disposition=r['status'] if hit else 'held_skip'))
    occurrences = {int(Path(p['path']).stem.rsplit('-', 1)[1]): p for p in source['occurrence_parts']}
    actions = pd.read_parquet(ROOT / 'data/strategy_three/2026-10-25-b1-v1/actions.parquet')
    action_map = dict(tuple(actions.groupby('ts_code', sort=False)))
    master = pd.read_parquet(ROOT / 'data/strategy_three/2026-10-25-b1-v1/master.parquet')
    delisted = {r.ts_code: None if pd.isna(r.delist_date) else pd.Timestamp(r.delist_date).date() for r in master.itertuples()}
    for number, quote_path in enumerate(manifest['quote_parts']):
        if number not in occurrences:
            continue
        signals = pd.read_parquet(INPUTS / occurrences[number]['path'])
        if signals.empty:
            continue
        for col in ('trade_date', 'setup_date'):
            signals[col] = pd.to_datetime(signals[col]).dt.date
        frame, exits = pd.read_parquet(quote_path), pd.read_parquet(manifest['exit_parts'][number])
        for f in (frame, exits):
            f['trade_date'] = pd.to_datetime(f.trade_date).dt.date
        stocks = dict(tuple(frame.merge(exits, on=['ts_code', 'trade_date'], validate='one_to_one').groupby('ts_code', sort=False)))
        rows = []
        for (mode, code), candidates in signals.groupby(['mode', 'ts_code'], sort=True):
            for bp in (10, 20):
                engine = confirmation_replay(stocks[code], calendar, action_map.get(code), bp=bp, delist_date=delisted.get(code))
                quotes = {calendar[i]: bar for i, bar in engine.bars.items()}
                busy = -1
                for r in candidates.sort_values('trade_date').itertuples():
                    record = dict(entry_mode=mode, bp=bp, ts_code=code, setup_date=r.setup_date, signal_date=r.trade_date)
                    assert r.setup_date < r.trade_date <= date(2026, 7, 3)
                    if indices[r.trade_date] < busy:
                        attempts.append(dict(record, disposition='held_skip'))
                        continue
                    event = engine.event_policy(r.trade_date, 'pure_flight60')
                    audit_actual_event(event, bp, quotes)
                    rows.append(dict(entry_mode=mode, bp=bp, setup_date=r.setup_date, **event))
                    attempts.append(dict(record, disposition=event['status']))
                    if event['entry_date'] is not None:
                        busy = event['exit_index'] if event['exit_index'] is not None else len(calendar)
        if rows:
            path = output / f'events-{number:04d}.parquet'
            table = pd.DataFrame(rows)
            table.to_parquet(path, index=False)
            manifest['event_parts'].append(dict(path=path.name, rows=len(table), sha256=sha256_file(path)))
            all_events.append(table)
        _write_json(output / 'manifest.json', manifest)
        if (number + 1) % 10 == 0:
            print(json.dumps(dict(parts=number + 1, new_events=sum(len(f) for f in all_events[1:]))), flush=True)
    pd.DataFrame(attempts).to_parquet(output / 'attempts.parquet', index=False)
    return pd.concat(all_events, ignore_index=True), calendar


def point(frame):
    return frame.return_10.where(frame.status.eq('closed'), frame.mark_return_10).where(~frame.status.eq('rejected'), 0.)


def analyze(events, output, calendar):
    rows, annual, comparisons = [], [], []
    attempts = pd.read_parquet(output / 'attempts.parquet')
    for (mode, bp), group in events.groupby(['entry_mode', 'bp']):
        row = dict(entry_mode=mode, bp=int(bp), **metrics(group))
        row['mean_actual'], row['same_fills_20bp'] = row.pop('mean_net_10'), row.pop('mean_net_20')
        a = attempts.loc[attempts.entry_mode.eq(mode) & attempts.bp.eq(bp)]
        row['raw_entry_signals'], row['held_skips'] = len(a), int(a.disposition.eq('held_skip').sum())
        values = pd.Series(point(group).to_numpy(), index=group.signal_date).groupby(level=0).mean()
        row['date_equal_return'] = float(values.mean())
        yearly = []
        for year, part in group.groupby(pd.to_datetime(group.signal_date).dt.year):
            y = dict(entry_mode=mode, bp=int(bp), year=int(year), **metrics(part))
            y['mean_actual'] = y.pop('mean_net_10')
            annual.append(y)
            yearly.append(y)
        row['positive_years_2021_2025'] = sum(2021 <= y['year'] <= 2025 and (y['mean_actual'] or 0) > 0 for y in yearly)
        closed = group.loc[group.status.eq('closed')]
        others = [closed.loc[pd.to_datetime(closed.signal_date).dt.year.ne(y), 'return_10'] for y in pd.to_datetime(closed.signal_date).dt.year.unique()]
        row['leave_one_year_positive'] = all(len(v) and v.mean() > 0 for v in others)
        rows.append(row)
        if mode != 'immediate':
            comparisons.append(dict(comparison_id=f'{mode}_{bp}', entry_mode=mode, bp=int(bp),
                **bootstrap(values.reindex(calendar, fill_value=0.).to_numpy())))
    family = testing_family(pd.read_csv(REFERENCE / 'testing-family.csv'), comparisons)
    for c, p in zip(comparisons, family.global_holm42.iloc[38:]):
        c['global_holm42'] = float(p)
    checks = []
    for mode in ('recovery', 'b2_proxy'):
        selected = [r for r in rows if r['entry_mode'] == mode]
        primary = next(c for c in comparisons if c['entry_mode'] == mode and c['bp'] == 10)
        absolute = all(r['closed_trades'] >= 500 and r['signal_days'] >= 100 and (r['win_rate'] or 0) >= .55
            and (r['mean_actual'] or 0) >= .02 and (r['profit_factor'] or 0) >= 1.5
            and r['date_equal_return'] > 0 and r['positive_years_2021_2025'] >= 4 and r['leave_one_year_positive'] for r in selected)
        statistical = primary['low'] > 0 and primary['global_holm42'] < .05
        checks.append(dict(entry_mode=mode, absolute_pass=bool(absolute), statistical_pass=bool(statistical),
            exploratory_candidate=bool(absolute and statistical), production_ready=False))
    for name, table in (('summary', rows), ('annual', annual), ('comparisons', comparisons)):
        pd.DataFrame(table).to_csv(output / f'{name}.csv', index=False)
    family.to_csv(output / 'testing-family.csv', index=False)
    _write_json(output / 'candidate-checks.json', checks)
    return rows


def run(output):
    output = Path(output).resolve()
    if output.exists():
        raise FileExistsError('fresh confirmation event output required')
    output.mkdir(parents=True)
    start = time.monotonic()
    manifest = dict(status='running', phase='inputs', baseline_id='strategy03.strict12.v1',
        entry_rules_changed=False, confirmation_entries_are_new_branches=True,
        full_cost_resimulation_20bp=True, historical_exploratory=True, goal_complete=False, production_changed=False)
    _write_json(output / 'manifest.json', manifest)
    try:
        source, old = freeze(output, manifest)
        manifest['phase'] = 'events'
        events, calendar = compute(output, manifest, source, old)
        rows = analyze(events, output, calendar)
        verify_baseline()
        for p, h in manifest['source_identities'].items():
            assert sha256_file(p) == h, p
        manifest.update(status='complete', phase='complete', elapsed_seconds=time.monotonic() - start,
            artifacts={str(p.relative_to(output)): sha256_file(p) for p in output.rglob('*') if p.is_file() and p.name != 'manifest.json'})
        _write_json(output / 'manifest.json', manifest)
        print(pd.DataFrame(rows)[['entry_mode', 'bp', 'raw_entry_signals', 'held_skips', 'closed_trades', 'win_rate', 'mean_actual', 'profit_factor']].to_string(index=False), flush=True)
    except Exception as exc:
        manifest.update(status='failed', error=f'{type(exc).__name__}: {exc}')
        _write_json(output / 'manifest.json', manifest)
        raise


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--output', type=Path, default=OUTPUT / 'strict12-confirm-events-v1')
    run(parser.parse_args().output)
