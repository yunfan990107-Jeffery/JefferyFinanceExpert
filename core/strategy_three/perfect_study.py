"""Registered strict12/four-shape research using immutable inputs and exits."""
import argparse
from collections import Counter
from datetime import date
import json
from pathlib import Path
import time

import numpy as np
import pandas as pd

from core.quant.data.repository import QuantRepository
from core.quant.factors.common import _compute_dual_line
from core.strategy_three.calendar_study import checked_parts, bootstrap
from core.strategy_three.exit_audit import audit_event
from core.strategy_three.perfect_signals import CONDITIONS, COHORTS, NEW_SIGNALS, build_signals, risk_context
from core.strategy_three.profit_rules import ProfitReplay
from core.strategy_three.replay_kernel_v2 import ReplayKernel
from core.strategy_three.study import OUTPUT, metrics
from core.strategy_two.analysis import holm
from core.strategy_two.inputs import ROOT, sha256_file, _write_json


BUNDLE = ROOT / 'data/strategy_three/2026-10-25-b1-v1'
POLICIES = ('fixed20', 'pure_flight60')
CUTOFF = date(2026, 7, 3)
PROTOCOL = OUTPUT / 'PERFECT-B1-PROTOCOL.md'


def build_inputs(output, manifest):
    ids = manifest['source_identities']
    source, paths = checked_parts(BUNDLE, 'parts', ids)
    strict, strict_paths = checked_parts(OUTPUT / 'strict-b1-v1', 'signal_parts', ids)
    exits, exit_paths = checked_parts(OUTPUT / 'exit-v1', 'feature_parts', ids)
    database = Path(source['source'])
    if sha256_file(database) != source['source_sha256']:
        raise ValueError('raw database identity drift')
    wal = Path(str(database) + '.wal')
    if wal.exists() and wal.stat().st_size:
        raise ValueError('active source WAL')
    ids[str(database)] = source['source_sha256']
    for name, digest in source['snapshot_hashes'].items():
        assert sha256_file(BUNDLE / name) == digest
        ids[str(BUNDLE / name)] = digest
    dependencies = {**source['dependencies']['current_hashes'], **source['code_hashes']}
    for name, digest in dependencies.items():
        assert sha256_file(ROOT / name) == digest, name
        ids[str(ROOT / name)] = digest
    for path in [Path(__file__), Path(__file__).with_name('perfect_signals.py'),
                 Path(__file__).with_name('profit_rules.py'), Path(__file__).with_name('replay_kernel_v2.py'),
                 Path(__file__).with_name('calendar_study.py'), PROTOCOL,
                 ROOT / 'core/quant/research/financial_point_in_time.py']:
        ids[str(path)] = sha256_file(path)
    knowledge = ROOT.parent / 'ZGFinanaceAgent'
    for name in ('wiki/system/完美B1.md', 'docs/少妇战法.md', 'wiki/concepts/N型结构.md', 'wiki/concepts/地量.md'):
        path = knowledge / name
        ids[str(path)] = sha256_file(path)
    manifest.update(calendar=source['calendar'], source_sha256=source['source_sha256'],
        source_bundle=str(BUNDLE), input_parts=[], warmup_parts=[], quote_parts=paths,
        exit_parts=exit_paths, strict_parts=strict_paths)
    repo = QuantRepository(database, read_only=True)
    folder = output / 'inputs'
    folder.mkdir()
    funnel, totals = Counter(), Counter()
    try:
        lo = repo.connection.execute('SELECT min(trade_date) FROM raw_daily').fetchone()[0]
        for number, path in enumerate(paths):
            frame = pd.read_parquet(path)
            frame['trade_date'] = pd.to_datetime(frame.trade_date).dt.date
            codes = sorted(frame.ts_code.unique())
            prior = repo.load_standard_bars(lo, date(2016, 1, 3), codes)
            warm = []
            for code, piece in prior.groupby('ts_code', sort=True):
                piece = piece.sort_values('trade_date').reset_index(drop=True)
                lines = _compute_dual_line(piece, {'white_span': 10, 'yellow_mas': [14, 28, 57, 114]})
                piece['white_line'], piece['yellow_line'] = lines.white_line, lines.yellow_line
                piece['j_value'], piece['risk_proxy'], piece['research_eligible'] = np.nan, False, False
                warm.append(piece)
            warm = pd.concat(warm, ignore_index=True) if warm else frame.iloc[:0].copy()
            history_path = folder / f'history-{number:04d}.parquet'
            warm.to_parquet(history_path, index=False)
            manifest['warmup_parts'].append(dict(path=str(history_path.relative_to(output)), rows=len(warm), sha256=sha256_file(history_path)))
            repo.connection.register('bars', frame[['ts_code', 'trade_date']])
            financial = risk_context(repo.connection)
            frame = frame.merge(financial, on=['ts_code', 'trade_date'], validate='one_to_one')
            old = pd.read_parquet(strict_paths[number])
            old['trade_date'] = pd.to_datetime(old.trade_date).dt.date
            frame = frame.merge(old[['ts_code', 'trade_date', 'strict_four']], on=['ts_code', 'trade_date'], validate='one_to_one')
            warm_map = dict(tuple(warm.groupby('ts_code', sort=False))) if len(warm) else {}
            signals = []
            for code, stock in frame.groupby('ts_code', sort=True):
                calculated = build_signals(stock, warm_map.get(code, stock.iloc[:0]))
                context = stock[['ts_code', 'trade_date', 'ann_date', 'end_date', 'q_roe', 'debt_to_assets',
                    'financial_age', 'risk_proxy', 'strict_four', 'legacy_v2']]
                calculated = calculated.merge(context, on=['ts_code', 'trade_date'], validate='one_to_one')
                calculated['risk_four'] = calculated.strict_four & calculated.c12_risk
                signals.append(calculated)
                observed = calculated.loc[calculated.trade_date <= CUTOFF]
                cumulative = np.ones(len(observed), dtype=bool)
                for condition in CONDITIONS:
                    cumulative &= observed[condition].to_numpy(bool)
                    funnel[condition] += int(cumulative.sum())
                for signal in COHORTS:
                    totals[signal] += int(observed[signal].sum())
            table = pd.concat(signals, ignore_index=True)
            assert len(table) == len(frame) and not table.duplicated(['ts_code', 'trade_date']).any()
            target = folder / f'signals-{number:04d}.parquet'
            table.to_parquet(target, index=False)
            manifest['input_parts'].append(dict(path=str(target.relative_to(output)), rows=len(table), sha256=sha256_file(target)))
            manifest.update(funnel=dict(funnel), signal_counts=dict(totals))
            _write_json(output / 'manifest.json', manifest)
            print(json.dumps(dict(phase='perfect_inputs', parts=number + 1, strict12=totals['strict12_proxy'],
                perfect=totals['perfect_union'])), flush=True)
    finally:
        repo.close()
    assert sha256_file(database) == source['source_sha256']
    assert not (wal.exists() and wal.stat().st_size)
    _write_json(output / 'input-freeze.json', dict(source_identities=ids,
        input_parts=manifest['input_parts'], warmup_parts=manifest['warmup_parts'],
        funnel=dict(funnel), signal_counts=dict(totals), outcomes_read=False))
    manifest['input_freeze_sha256'] = sha256_file(output / 'input-freeze.json')
    manifest['phase'] = 'events'
    _write_json(output / 'manifest.json', manifest)


def run_events(output, manifest):
    calendar = [date.fromisoformat(d) for d in manifest['calendar']]
    indices = {d: i for i, d in enumerate(calendar)}
    actions = pd.read_parquet(BUNDLE / 'actions.parquet')
    action_map = dict(tuple(actions.groupby('ts_code', sort=False)))
    master = pd.read_parquet(BUNDLE / 'master.parquet')
    delist = {r.ts_code: None if pd.isna(r.delist_date) else pd.Timestamp(r.delist_date).date() for r in master.itertuples()}
    manifest.update(event_parts=[], counts={f'{c}:{p}': dict(raw_signals=0, held_skips=0, attempts=0)
        for c in COHORTS for p in POLICIES}, independently_audited=0)
    for number, part in enumerate(manifest['input_parts']):
        frame = pd.read_parquet(manifest['quote_parts'][number])
        exits = pd.read_parquet(manifest['exit_parts'][number])
        signals = pd.read_parquet(output / part['path'])
        for f in (frame, exits, signals):
            f['trade_date'] = pd.to_datetime(f.trade_date).dt.date
        frame = frame.merge(exits, on=['ts_code', 'trade_date'], validate='one_to_one')
        fields = [c for c in COHORTS if c not in frame]
        frame = frame.merge(signals[['ts_code', 'trade_date', *fields]], on=['ts_code', 'trade_date'], validate='one_to_one')
        rows = []
        for code, stock in frame.groupby('ts_code', sort=True):
            if not stock[list(COHORTS)].any(axis=None):
                continue
            engines = {p: cls(stock, calendar, action_map.get(code), delist_date=delist.get(code))
                       for p, cls in [('fixed20', ReplayKernel), ('pure_flight60', ProfitReplay)]}
            cache = {}
            quotes = {calendar[i]: bar for i, bar in engines['fixed20'].bars.items()}
            for cohort in COHORTS:
                days = list(stock.loc[stock[cohort] & stock.trade_date.le(CUTOFF), 'trade_date'])
                for policy in POLICIES:
                    count = manifest['counts'][f'{cohort}:{policy}']
                    count['raw_signals'] += len(days)
                    busy = -1
                    for day in days:
                        if indices[day] < busy:
                            count['held_skips'] += 1
                            continue
                        key = (day, policy)
                        if key not in cache:
                            event = engines[policy].event_policy(day, policy)
                            audit_event(event, quotes)
                            manifest['independently_audited'] += 1
                            cache[key] = event
                        event = cache[key]
                        rows.append(dict(cohort=cohort, **event))
                        count['attempts'] += 1
                        if event['entry_date'] is not None:
                            busy = event['exit_index'] if event['exit_index'] is not None else len(calendar)
        if rows:
            target = output / f'events-{number:04d}.parquet'
            pd.DataFrame(rows).to_parquet(target, index=False)
            manifest['event_parts'].append(dict(path=target.name, rows=len(rows), sha256=sha256_file(target)))
        _write_json(output / 'manifest.json', manifest)
        print(json.dumps(dict(phase='perfect_events', parts=number + 1,
            events=sum(p['rows'] for p in manifest['event_parts']))), flush=True)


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
        row['gate_checks'] = json.dumps(checks)
    summary = pd.DataFrame(rows)
    summary.to_csv(output / 'summary.csv', index=False)
    pd.DataFrame(annual).to_csv(output / 'annual.csv', index=False)
    pd.DataFrame(family).to_csv(output / 'testing-family.csv', index=False)
    return summary


def run(output):
    output = Path(output).resolve()
    if output.exists():
        raise FileExistsError('fresh output required')
    output.mkdir(parents=True)
    started = time.monotonic()
    manifest = dict(status='running', phase='inputs', source_identities={},
        historical_exploratory=True, goal_complete=False, production_changed=False,
        full_cost_resimulation_20bp=False, stress_same_fills=True,
        evaluation_signal_end=str(CUTOFF), cohorts=list(COHORTS), policies=list(POLICIES),
        risk_is_proxy=True, shapes_are_engineering_proxies=True,
        bootstrap=dict(samples=10000, block=60, seed=20261027, family=12))
    _write_json(output / 'manifest.json', manifest)
    try:
        build_inputs(output, manifest)
        run_events(output, manifest)
        events = pd.concat([pd.read_parquet(output / p['path']) for p in manifest['event_parts']], ignore_index=True)
        events['signal_date'] = pd.to_datetime(events.signal_date).dt.date
        calendar = [date.fromisoformat(d) for d in manifest['calendar'] if d <= str(CUTOFF)]
        summary = analyze(events, calendar, output)
        for name, digest in manifest['source_identities'].items():
            assert sha256_file(Path(name)) == digest, name
        manifest.update(status='complete', phase='complete', event_count=len(events),
            candidate_passes=int(summary.candidate_pass.sum()), elapsed_seconds=time.monotonic() - started,
            output_hashes={p.name: sha256_file(p) for p in output.glob('*.csv')})
        _write_json(output / 'manifest.json', manifest)
        print(summary[['cohort', 'policy', 'closed_trades', 'win_rate', 'mean_net_10', 'candidate_pass']].to_string(index=False), flush=True)
    except Exception as exc:
        manifest.update(status='failed', error=f'{type(exc).__name__}: {exc}')
        _write_json(output / 'manifest.json', manifest)
        raise


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--output', type=Path, default=OUTPUT / 'perfect-b1-v1')
    run(parser.parse_args().output)
