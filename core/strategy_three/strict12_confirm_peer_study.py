"""Registered confirmation-date controls, frozen before control outcome reads."""
import argparse
from datetime import date
import json
from pathlib import Path
import time

import duckdb
import pandas as pd

from core.strategy_three.calendar_study import bootstrap, checked_parts
from core.strategy_three.stall4_audit import audit_actual_event
from core.strategy_three.strict12_baseline import verify_baseline
from core.strategy_three.strict12_confirm_peers import MODES, match_confirmations, pair_confirmation_events, testing_family
from core.strategy_three.strict12_confirm_study import confirmation_replay
from core.strategy_three.study import OUTPUT
from core.strategy_two.inputs import ROOT, _write_json, sha256_file

INPUTS = OUTPUT / 'strict12-confirm-inputs-v1'
REFERENCE = OUTPUT / 'strict12-confirm-events-v1'


def freeze_matching(output, manifest):
    verify_baseline()
    cm = json.loads((INPUTS / 'manifest.json').read_text(encoding='utf-8'))
    rm = json.loads((REFERENCE / 'manifest.json').read_text(encoding='utf-8'))
    assert cm['status'] == rm['status'] == 'complete'
    identities = {**cm['source_identities'], **rm['source_identities']}
    for root, m, label in ((INPUTS, cm, 'INPUT'), (REFERENCE, rm, 'EVENT')):
        validation = OUTPUT / f'STRICT12-CONFIRM-{label}-VALIDATION.json'
        v = json.loads(validation.read_text(encoding='utf-8'))
        verifier = OUTPUT / f'verify_strict12_confirm_{"inputs" if label == "INPUT" else "events"}.py'
        assert v['status'] == 'passed' and v['run_manifest_sha256'] == sha256_file(root / 'manifest.json')
        assert v['verifier_sha256'] == sha256_file(verifier)
        for p in (root / 'manifest.json', validation, verifier):
            identities[str(p)] = sha256_file(p)
        for name, digest in m['artifacts'].items():
            assert sha256_file(root / name) == digest, name
            identities[str(root / name)] = digest
    for p, h in identities.items():
        assert sha256_file(p) == h, p
    perfect = Path(cm['parent_manifest']).parent
    _, signals = checked_parts(perfect, 'input_parts', identities)
    _, styles = checked_parts(ROOT / 'data/strategy_two/2026-10-22-brick-v1', 'parts', identities)
    _, contexts = checked_parts(OUTPUT / 'entry-quality-v2', 'context_parts', identities)
    for p in (Path(__file__), Path(__file__).with_name('strict12_confirm_peers.py'),
              Path(__file__).with_name('tail_inputs.py'), OUTPUT / 'STRICT12-CONFIRM-PEER-PROTOCOL.md'):
        identities[str(p)] = sha256_file(p)
    requests = pd.concat([pd.read_parquet(INPUTS / p['path']) for p in cm['occurrence_parts']], ignore_index=True)
    requests = requests.rename(columns={'mode': 'cohort', 'trade_date': 'signal_date'})[['cohort', 'ts_code', 'signal_date', 'setup_date']]
    requests['signal_date'] = pd.to_datetime(requests.signal_date).dt.date
    assert requests.groupby('cohort').size().to_dict() == {'b2_proxy': 48, 'recovery': 785}
    requests.to_parquet(output / 'raw-signals.parquet', index=False)
    con = duckdb.connect()
    con.execute('SET threads=4')
    con.execute("SET memory_limit='3GB'")
    try:
        for name, paths in [('q', cm['quote_parts']), ('s', signals), ('st', styles), ('c', contexts)]:
            con.read_parquet(paths).create_view(name)
        con.register('requests', requests)
        assert con.execute('''SELECT count(*) FROM q FULL JOIN st USING(ts_code,trade_date)
            WHERE q.ts_code IS NULL OR st.ts_code IS NULL OR q.close IS DISTINCT FROM st.close
            OR q.continuous_close IS DISTINCT FROM st.continuous_close
            OR q.research_eligible IS DISTINCT FROM st.research_eligible''').fetchone()[0] == 0
        links, universes = [], []
        for year in range(2016, 2027):
            tasks = requests.loc[pd.to_datetime(requests.signal_date).dt.year.eq(year)]
            if tasks.empty:
                continue
            pool = con.execute('''SELECT q.ts_code,q.trade_date,q.is_entry_eligible,q.is_tradable,
                q.research_eligible,q.is_st_approx,s.c12_risk,c.industry,st.trend20,st.vol20,st.liquidity20
                FROM q JOIN s USING(ts_code,trade_date) JOIN st USING(ts_code,trade_date)
                JOIN c USING(ts_code,trade_date) WHERE s.c12_risk AND year(q.trade_date)=?
                AND q.trade_date IN (SELECT signal_date FROM requests)''', [year]).df()
            pool['trade_date'] = pd.to_datetime(pool.trade_date).dt.date
            path = output / f'universe-{year}.parquet'
            pool.to_parquet(path, index=False)
            universes.append(dict(path=path.name, rows=len(pool), sha256=sha256_file(path)))
            links.append(match_confirmations(pool, tasks.drop(columns='setup_date')))
            print(json.dumps(dict(phase='confirm_peer_matching', year=year, requests=len(tasks))), flush=True)
        matches = pd.concat(links, ignore_index=True)
        assert len(matches) == 833 and not matches.duplicated(['cohort', 'ts_code', 'trade_date']).any()
        matches.to_parquet(output / 'matches.parquet', index=False)
        chosen = matches.loc[matches.matched, ['trade_date', 'control_0', 'control_1', 'control_2']]
        controls = chosen.melt(id_vars='trade_date', value_name='ts_code')[['trade_date', 'ts_code']].drop_duplicates()
        controls = controls.rename(columns={'trade_date': 'signal_date'}).sort_values(['ts_code', 'signal_date'])
        controls.to_parquet(output / 'control-requests.parquet', index=False)
        frozen = dict(source_identities=identities, universe_parts=universes, new_control_outcomes_read=False,
            match_sha256=sha256_file(output / 'matches.parquet'), request_sha256=sha256_file(output / 'control-requests.parquet'),
            raw_signal_sha256=sha256_file(output / 'raw-signals.parquet'))
        _write_json(output / 'input-freeze.json', frozen)
        manifest.update(phase='controls', source_identities=identities, calendar=cm['calendar'],
            quote_parts=cm['quote_parts'], exit_parts=rm['exit_parts'], universe_parts=universes,
            input_freeze_sha256=sha256_file(output / 'input-freeze.json'), raw_confirmations=833,
            unique_control_code_days=len(controls), control_parts=[],
            raw_coverage=matches.groupby('cohort').matched.mean().to_dict())
        _write_json(output / 'manifest.json', manifest)
    finally:
        con.close()


def compute_controls(output, manifest):
    # No control outcome exists until all matching/request files are frozen.
    calendar = [date.fromisoformat(d) for d in manifest['calendar']]
    tasks = pd.read_parquet(output / 'control-requests.parquet')
    tasks['signal_date'] = pd.to_datetime(tasks.signal_date).dt.date
    by_code = dict(tuple(tasks.groupby('ts_code', sort=False)))
    bundle = ROOT / 'data/strategy_three/2026-10-25-b1-v1'
    actions = pd.read_parquet(bundle / 'actions.parquet')
    action_map = dict(tuple(actions.groupby('ts_code', sort=False)))
    master = pd.read_parquet(bundle / 'master.parquet')
    delists = {r.ts_code: None if pd.isna(r.delist_date) else pd.Timestamp(r.delist_date).date() for r in master.itertuples()}
    total = 0
    for i, path in enumerate(manifest['quote_parts']):
        frame, exits = pd.read_parquet(path), pd.read_parquet(manifest['exit_parts'][i])
        for f in (frame, exits):
            f['trade_date'] = pd.to_datetime(f.trade_date).dt.date
        frame = frame.merge(exits, on=['ts_code', 'trade_date'], validate='one_to_one')
        rows = []
        for code, stock in frame.groupby('ts_code', sort=True):
            if code not in by_code:
                continue
            for bp in (10, 20):
                engine = confirmation_replay(stock, calendar, action_map.get(code), bp=bp, delist_date=delists.get(code))
                quotes = {calendar[j]: b for j, b in engine.bars.items()}
                for day in by_code[code].signal_date:
                    event = engine.event_policy(day, 'pure_flight60')
                    audit_actual_event(event, bp, quotes)
                    rows.append(dict(bp=bp, **event))
        if rows:
            path = output / f'controls-{i:04d}.parquet'
            pd.DataFrame(rows).to_parquet(path, index=False)
            manifest['control_parts'].append(dict(path=path.name, rows=len(rows), sha256=sha256_file(path)))
            total += len(rows)
        _write_json(output / 'manifest.json', manifest)
        if (i + 1) % 10 == 0:
            print(json.dumps(dict(phase='confirm_peer_controls', parts=i + 1, events=total)), flush=True)
    assert total == 2 * manifest['unique_control_code_days']


def analyze(output, manifest):
    reference = json.loads((REFERENCE / 'manifest.json').read_text(encoding='utf-8'))
    targets = pd.concat([pd.read_parquet(REFERENCE / p['path']) for p in reference['event_parts']], ignore_index=True)
    targets = targets.loc[targets.entry_mode.isin(MODES)].copy()
    assert len(targets) == 1662
    targets['signal_date'] = pd.to_datetime(targets.signal_date).dt.date
    targets.to_parquet(output / 'targets.parquet', index=False)
    controls = pd.concat([pd.read_parquet(output / p['path']) for p in manifest['control_parts']], ignore_index=True)
    controls['signal_date'] = pd.to_datetime(controls.signal_date).dt.date
    matches = pd.read_parquet(output / 'matches.parquet')
    matches['trade_date'] = pd.to_datetime(matches.trade_date).dt.date
    paired = pair_confirmation_events(targets, matches, controls)
    paired.to_parquet(output / 'paired-events.parquet', index=False)
    calendar = [date.fromisoformat(d) for d in manifest['calendar'] if d <= '2026-07-03']
    rows, annual, comparisons = [], [], []
    for (mode, bp), part in paired.groupby(['entry_mode', 'bp'], sort=True):
        matched = part.loc[part.matched]
        daily = matched.groupby('signal_date').increment.mean()
        stats = bootstrap(daily.reindex(calendar, fill_value=0.).to_numpy())
        cid = f'{mode}_{bp}'
        comparisons.append(dict(comparison_id=cid, entry_mode=mode, bp=int(bp), **stats))
        row = dict(entry_mode=mode, bp=int(bp), attempts=len(part), matched_attempts=len(matched),
            coverage=float(part.matched.mean()), matched_dates=len(daily), target_all=float(part.target_point.mean()),
            matched_target=float(matched.target_point.mean()), peer_mean=float(matched.peer_mean.mean()),
            increment=float(matched.increment.mean()), date_equal_increment=float(daily.mean()),
            unmatched_target=float(part.loc[~part.matched, 'target_point'].mean()),
            clean_pairs=int(matched.clean_pair.sum()), clean_increment=float(matched.loc[matched.clean_pair, 'increment'].mean()),
            open_targets=int(part.status.str.startswith('open').sum()),
            open_control_links=int(matched[[f'c{i}_peer_open' for i in range(3)]].sum().sum()),
            worst_increment=float(matched.worst_increment.mean()),
            positive_increment_years_2021_2025=0,
            worst_leave_one_year_daily=min(float(daily.loc[pd.to_datetime(daily.index).year.ne(y)].mean()) for y in range(2016, 2027)))
        for year in range(2016, 2027):
            g = part.loc[pd.to_datetime(part.signal_date).dt.year.eq(year)]
            sample = g.loc[g.matched]
            inc = float(sample.increment.mean()) if len(sample) else None
            annual.append(dict(entry_mode=mode, bp=int(bp), year=year, attempts=len(g), matched=len(sample),
                target=float(sample.target_point.mean()) if len(sample) else None,
                peers=float(sample.peer_mean.mean()) if len(sample) else None, increment=inc))
            row['positive_increment_years_2021_2025'] += int(2021 <= year <= 2025 and inc is not None and inc > 0)
        rows.append(row)
    family = testing_family(pd.read_csv(REFERENCE / 'testing-family.csv'), comparisons)
    absolute = {c['entry_mode']: c['exploratory_candidate'] for c in json.loads((REFERENCE / 'candidate-checks.json').read_text(encoding='utf-8'))}
    for row, c, adj in zip(rows, comparisons, family.global_holm46.iloc[42:]):
        c['global_holm46'] = float(adj)
        row.update(ci_low=c['low'], ci_high=c['high'], p_value=c['p_value'], global_holm46=float(adj))
        stress = next(r for r in rows if r['entry_mode'] == row['entry_mode'] and r['bp'] == 20)
        checks = dict(coverage=row['coverage'] >= .8, support=row['matched_attempts'] >= 500 and row['matched_dates'] >= 100,
            increment=row['ci_low'] > 0 and adj < .05 and row['increment'] > 0 and stress['increment'] > 0,
            years=row['positive_increment_years_2021_2025'] >= 4, leave=row['worst_leave_one_year_daily'] > 0,
            original_absolute=absolute[row['entry_mode']])
        row['gate_checks'] = json.dumps({k: bool(v) for k, v in checks.items()})
        row['candidate_pass'] = bool(all(checks.values()))
    for name, table in (('summary', rows), ('annual', annual), ('comparisons', comparisons)):
        pd.DataFrame(table).to_csv(output / f'{name}.csv', index=False)
    family.to_csv(output / 'testing-family.csv', index=False)
    return rows


def run(output):
    output = Path(output).resolve()
    if output.exists():
        raise FileExistsError('fresh confirmation peer output required')
    output.mkdir(parents=True)
    start = time.monotonic()
    manifest = dict(status='running', phase='matching', baseline_id='strategy03.strict12.v1',
        entry_rules_changed=False, production_changed=False, goal_complete=False,
        full_cost_resimulation_20bp=True, historical_exploratory=True)
    _write_json(output / 'manifest.json', manifest)
    try:
        freeze_matching(output, manifest)
        compute_controls(output, manifest)
        rows = analyze(output, manifest)
        verify_baseline()
        for p, h in manifest['source_identities'].items():
            assert sha256_file(p) == h, p
        manifest.update(status='complete', phase='complete', elapsed_seconds=time.monotonic() - start,
            candidate_passes=sum(r['candidate_pass'] for r in rows),
            artifacts={str(p.relative_to(output)): sha256_file(p) for p in output.rglob('*') if p.is_file() and p.name != 'manifest.json'})
        _write_json(output / 'manifest.json', manifest)
        print(pd.DataFrame(rows).to_string(index=False), flush=True)
    except Exception as exc:
        manifest.update(status='failed', error=f'{type(exc).__name__}: {exc}')
        _write_json(output / 'manifest.json', manifest)
        raise


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--output', type=Path, default=OUTPUT / 'strict12-confirm-peers-v1')
    run(parser.parse_args().output)
