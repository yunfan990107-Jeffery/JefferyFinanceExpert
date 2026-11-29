"""Frozen B1-12 v1 conditional peer study; no entry-rule optimization."""
import argparse
from datetime import date
import json
from pathlib import Path
import time

import duckdb
import numpy as np
import pandas as pd

from core.strategy_three.calendar_study import checked_parts, bootstrap
from core.strategy_three.entry_study import pair_events
from core.strategy_three.exit_audit import audit_event
from core.strategy_three.profit_rules import ProfitReplay
from core.strategy_three.replay_kernel_v2 import ReplayKernel
from core.strategy_three.strict12_baseline import BASELINE, verify_baseline, match_baseline
from core.strategy_three.study import OUTPUT, metrics
from core.strategy_two.analysis import holm
from core.strategy_two.inputs import ROOT, sha256_file, _write_json


POLICIES = ('fixed20', 'pure_flight60')


def build_matches(output, manifest):
    baseline = verify_baseline()
    parent = ROOT / baseline['reference_run']
    pm = json.loads((parent / 'manifest.json').read_text(encoding='utf-8'))
    ids = manifest['source_identities']
    for name, digest in pm['source_identities'].items():
        assert sha256_file(Path(name)) == digest, name
        ids[name] = digest
    _, signal_paths = checked_parts(parent, 'input_parts', ids)
    _, quote_paths = checked_parts(ROOT / 'data/strategy_three/2026-10-25-b1-v1', 'parts', ids)
    style_root = ROOT / 'data/strategy_two/2026-10-22-brick-v1'
    style, style_paths = checked_parts(style_root, 'parts', ids)
    _, context_paths = checked_parts(OUTPUT / 'entry-quality-v2', 'context_parts', ids)
    assert style['source_sha256'] == pm['source_sha256']
    for path in [BASELINE, Path(__file__), Path(__file__).with_name('strict12_baseline.py'),
                 Path(__file__).with_name('tail_inputs.py'), Path(__file__).with_name('entry_study.py'),
                 Path(__file__).with_name('calendar_study.py'), OUTPUT / 'STRICT12-PEER-PROTOCOL.md',
                 parent / 'testing-family.csv']:
        ids[str(path)] = sha256_file(path)
    con = duckdb.connect()
    con.execute('SET threads=4')
    con.execute("SET memory_limit='3GB'")
    for name, paths in [('q', quote_paths), ('s', signal_paths), ('st', style_paths), ('c', context_paths)]:
        con.read_parquet(paths).create_view(name)
    try:
        assert con.execute('''SELECT count(*) FROM q FULL JOIN st USING(ts_code,trade_date)
            WHERE q.ts_code IS NULL OR st.ts_code IS NULL OR q.close IS DISTINCT FROM st.close
                OR q.continuous_close IS DISTINCT FROM st.continuous_close
                OR q.research_eligible IS DISTINCT FROM st.research_eligible''').fetchone()[0] == 0
        requests = con.execute('''SELECT 'strict12_proxy' cohort,ts_code,trade_date signal_date
            FROM s WHERE strict12_proxy AND trade_date<=DATE '2026-07-03'
            ORDER BY ts_code,trade_date''').df()
        requests['signal_date'] = pd.to_datetime(requests.signal_date).dt.date
        assert len(requests) == 2797
        requests.to_parquet(output / 'raw-signals.parquet', index=False)
        con.register('requests', requests)
        links, style_parts = [], []
        for year in range(2016, 2027):
            tasks = requests.loc[pd.to_datetime(requests.signal_date).dt.year.eq(year)]
            if tasks.empty:
                continue
            pool = con.execute('''SELECT q.ts_code,q.trade_date,q.is_entry_eligible,q.is_tradable,
                s.c12_risk,s.strict12_proxy,c.industry,st.trend20,st.vol20,st.liquidity20
                FROM q JOIN s USING(ts_code,trade_date) JOIN st USING(ts_code,trade_date)
                JOIN c USING(ts_code,trade_date) WHERE s.c12_risk AND year(q.trade_date)=?
                AND q.trade_date IN (SELECT signal_date FROM requests)''', [year]).df()
            pool['trade_date'] = pd.to_datetime(pool.trade_date).dt.date
            path = output / f'universe-{year}.parquet'
            pool.to_parquet(path, index=False)
            style_parts.append(dict(path=path.name, rows=len(pool), sha256=sha256_file(path)))
            links.append(match_baseline(pool, tasks))
            print(json.dumps(dict(phase='strict12_match', year=year, raw_signals=len(tasks))), flush=True)
        matches = pd.concat(links, ignore_index=True)
        assert len(matches) == len(requests) and not matches.duplicated(['ts_code', 'trade_date']).any()
        matches.to_parquet(output / 'matches.parquet', index=False)
        selected = matches.loc[matches.matched, ['trade_date', 'control_0', 'control_1', 'control_2']]
        control_requests = selected.melt(id_vars=['trade_date'], value_name='ts_code')[['trade_date', 'ts_code']].drop_duplicates()
        control_requests = control_requests.rename(columns={'trade_date': 'signal_date'})
        control_requests.to_parquet(output / 'control-requests.parquet', index=False)
        _write_json(output / 'input-freeze.json', dict(source_identities=ids,
            universe_parts=style_parts, match_sha256=sha256_file(output / 'matches.parquet'),
            raw_signal_sha256=sha256_file(output / 'raw-signals.parquet'),
            request_sha256=sha256_file(output / 'control-requests.parquet'), outcomes_read=False))
        manifest.update(phase='controls', parent_run=str(parent), calendar=pm['calendar'],
            quote_parts=quote_paths, exit_parts=pm['exit_parts'], universe_parts=style_parts,
            input_freeze_sha256=sha256_file(output / 'input-freeze.json'),
            raw_signals=len(requests), raw_matching_coverage=float(matches.matched.mean()),
            unique_control_code_days=len(control_requests), control_parts=[])
        _write_json(output / 'manifest.json', manifest)
    finally:
        con.close()


def controls(output, manifest):
    parent = Path(manifest['parent_run'])
    pm = json.loads((parent / 'manifest.json').read_text(encoding='utf-8'))
    # First outcome read happens after the link/request freeze above.
    targets = pd.concat([pd.read_parquet(Path(p['path'])) for p in pm['event_parts']], ignore_index=True)
    targets = targets.loc[targets.cohort.eq('strict12_proxy')].assign(group='strict12_baseline')
    targets['signal_date'] = pd.to_datetime(targets.signal_date).dt.date
    targets.to_parquet(output / 'targets.parquet', index=False)
    calendar = [date.fromisoformat(d) for d in manifest['calendar']]
    tasks = pd.read_parquet(output / 'control-requests.parquet')
    tasks['signal_date'] = pd.to_datetime(tasks.signal_date).dt.date
    by_code = dict(tuple(tasks.groupby('ts_code', sort=False)))
    bundle = Path(pm['source_bundle'])
    actions = pd.read_parquet(bundle / 'actions.parquet')
    actions_by_code = dict(tuple(actions.groupby('ts_code', sort=False)))
    master = pd.read_parquet(bundle / 'master.parquet')
    delist = {r.ts_code: None if pd.isna(r.delist_date) else pd.Timestamp(r.delist_date).date() for r in master.itertuples()}
    for index, path in enumerate(manifest['quote_parts']):
        frame = pd.read_parquet(path)
        exits = pd.read_parquet(manifest['exit_parts'][index])
        for f in (frame, exits):
            f['trade_date'] = pd.to_datetime(f.trade_date).dt.date
        frame = frame.merge(exits, on=['ts_code', 'trade_date'], validate='one_to_one')
        rows = []
        for code, stock in frame.groupby('ts_code', sort=True):
            if code not in by_code:
                continue
            engines = dict(fixed20=ReplayKernel(stock, calendar, actions_by_code.get(code), delist_date=delist.get(code)),
                pure_flight60=ProfitReplay(stock, calendar, actions_by_code.get(code), delist_date=delist.get(code)))
            quotes = {calendar[i]: bar for i, bar in engines['fixed20'].bars.items()}
            for day in by_code[code].signal_date:
                for policy in POLICIES:
                    event = engines[policy].event_policy(day, policy)
                    audit_event(event, quotes)
                    rows.append(event)
        if rows:
            target = output / f'controls-{index:04d}.parquet'
            pd.DataFrame(rows).to_parquet(target, index=False)
            manifest['control_parts'].append(dict(path=target.name, rows=len(rows), sha256=sha256_file(target)))
        _write_json(output / 'manifest.json', manifest)
        if (index + 1) % 10 == 0:
            print(json.dumps(dict(phase='strict12_controls', parts=index + 1,
                events=sum(p['rows'] for p in manifest['control_parts']))), flush=True)
    return targets


def analyze(output, manifest, targets):
    controls = pd.concat([pd.read_parquet(output / p['path']) for p in manifest['control_parts']], ignore_index=True)
    controls['signal_date'] = pd.to_datetime(controls.signal_date).dt.date
    assert not controls.duplicated(['ts_code', 'signal_date', 'policy']).any()
    matches = pd.read_parquet(output / 'matches.parquet')
    matches['trade_date'] = pd.to_datetime(matches.trade_date).dt.date
    paired = pair_events(targets, matches, controls)
    rows, annual = [], []
    calendar = [date.fromisoformat(d) for d in manifest['calendar'] if d <= '2026-07-03']
    for policy in POLICIES:
        part = paired.loc[paired.policy.eq(policy)]
        matched = part.loc[part.matched]
        daily = matched.groupby('signal_date').increment_10.mean()
        stats = bootstrap(daily.reindex(calendar, fill_value=0.).to_numpy()) if len(daily) >= 2 else dict(mean=0., low=0., high=0., p_value=1.)
        row = dict(policy=policy, **metrics(part), matched_attempts=len(matched),
            matching_coverage=len(matched) / len(part), matched_signal_days=len(daily),
            matched_target_10=float(matched.point_10.mean()), peer_mean_10=float(matched.control_10.mean()),
            increment_10=float(matched.increment_10.mean()), increment_20=float(matched.increment_20.mean()),
            date_equal_increment=float(daily.mean()), ci_low=stats['low'], ci_high=stats['high'], p_value=stats['p_value'],
            clean_pairs=int(matched.clean_pair.sum()), clean_increment=float(matched.loc[matched.clean_pair, 'increment_10'].mean()),
            nonmatched_target_10=float(part.loc[~part.matched, 'point_10'].mean()),
            worst_leave_one_year_daily=min(float(daily.loc[pd.to_datetime(daily.index).year != y].mean()) for y in range(2016, 2027)),
            positive_increment_years_2021_2025=0)
        for year in range(2016, 2027):
            subset = part.loc[pd.to_datetime(part.signal_date).dt.year.eq(year)]
            sample = subset.loc[subset.matched]
            inc = float(sample.increment_10.mean()) if len(sample) else None
            annual.append(dict(policy=policy, year=year, attempts=len(subset), matched=len(sample),
                increment_10=inc, target=float(sample.point_10.mean()) if len(sample) else None,
                peers=float(sample.control_10.mean()) if len(sample) else None))
            row['positive_increment_years_2021_2025'] += int(2021 <= year <= 2025 and inc is not None and inc > 0)
        rows.append(row)
    previous = pd.read_csv(Path(manifest['parent_run']) / 'testing-family.csv')[['cohort', 'policy', 'p_value']]
    assert len(previous) == 12
    family = previous.to_dict('records') + [dict(cohort='strict12_peer', policy=r['policy'], p_value=r['p_value']) for r in rows]
    global_p = holm([r['p_value'] for r in family], family_size=14)
    local_p = holm([r['p_value'] for r in rows], family_size=2)
    for record, adjusted in zip(family, global_p):
        record['global_holm14'] = float(adjusted)
    for row, global_adjusted, local_adjusted in zip(rows, global_p[-2:], local_p):
        row.update(global_holm14=float(global_adjusted), local_holm2=float(local_adjusted))
        checks = dict(coverage=row['matching_coverage'] >= .8, size=row['matched_attempts'] >= 500 and row['matched_signal_days'] >= 100,
            increment=row['ci_low'] > 0 and global_adjusted < .05, stress=row['increment_20'] > 0,
            years=row['positive_increment_years_2021_2025'] >= 4, leave=row['worst_leave_one_year_daily'] > 0)
        row['selection_evidence_pass'] = bool(all(checks.values()))
        row['candidate_pass'] = bool(row['selection_evidence_pass'] and (row['win_rate'] or 0) >= .55
                                    and (row['mean_net_10'] or 0) >= .02 and (row['profit_factor'] or 0) >= 1.5)
        row['gate_checks'] = json.dumps({k: bool(v) for k, v in checks.items()})
    pd.DataFrame(rows).to_csv(output / 'summary.csv', index=False)
    pd.DataFrame(annual).to_csv(output / 'annual.csv', index=False)
    pd.DataFrame(family).to_csv(output / 'testing-family.csv', index=False)
    paired.to_parquet(output / 'paired-events.parquet', index=False)
    return rows


def run(output):
    output = Path(output).resolve()
    if output.exists():
        raise FileExistsError('fresh output directory required')
    output.mkdir(parents=True)
    started = time.monotonic()
    m = dict(status='running', phase='matching', source_identities={},
        baseline_id='strategy03.strict12.v1', entry_rules_changed=False, production_changed=False,
        historical_exploratory=True, goal_complete=False, full_cost_resimulation_20bp=False)
    _write_json(output / 'manifest.json', m)
    try:
        build_matches(output, m)
        target = controls(output, m)
        result = analyze(output, m, target)
        verify_baseline()
        for name, digest in m['source_identities'].items():
            assert sha256_file(Path(name)) == digest, name
        m.update(status='complete', phase='complete', elapsed_seconds=time.monotonic() - started,
            candidate_passes=sum(r['candidate_pass'] for r in result),
            control_events=sum(p['rows'] for p in m['control_parts']),
            output_hashes={p.name: sha256_file(p) for p in output.glob('*') if p.is_file() and p.name != 'manifest.json'})
        _write_json(output / 'manifest.json', m)
        print(pd.DataFrame(result).to_string(index=False), flush=True)
    except Exception as exc:
        m.update(status='failed', error=f'{type(exc).__name__}: {exc}')
        _write_json(output / 'manifest.json', m)
        raise


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--output', type=Path, default=OUTPUT / 'strict12-peers-v1')
    run(parser.parse_args().output)
