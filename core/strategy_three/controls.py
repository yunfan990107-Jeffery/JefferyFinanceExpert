"""Label-blind same-date B1 peers and fixed breadth diagnostics, never production."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import time

import duckdb
import numpy as np
import pandas as pd

from core.strategy_two.analysis import block_interval, holm
from core.strategy_two.events import StockReplay
from core.strategy_two.inputs import ROOT, sha256_file, _write_json
from core.strategy_two.matching import match_day, FIELDS
from core.strategy_three.study import OUTPUT

VARIANTS = ('legacy_v2', 'preparation', 'wave_confirm')
POLICIES = tuple(v+'_h10' for v in VARIANTS)
SCENES = ('low__improving', 'low__nonimproving', 'high__improving', 'high__nonimproving')
FLAGS = ('ca_approx', 'feature_anomaly_recent', 'holding_anomaly', 'unmodeled_action')


def control_requests(targets, matches):
    selected = targets.loc[targets.policy.isin(POLICIES), ['policy', 'ts_code', 'signal_date']].copy()
    selected['variant'] = selected.policy.str.removesuffix('_h10')
    links = matches.rename(columns={'trade_date': 'signal_date'})
    pairs = selected.merge(links, on=['ts_code', 'signal_date', 'variant'], validate='one_to_one')
    pairs = pairs.loc[pairs.matched]
    result = pairs.drop(columns='ts_code').melt(id_vars=['signal_date'], value_vars=[f'control_{i}' for i in range(3)],
                        value_name='ts_code').loc[:, ['ts_code', 'signal_date']].dropna().drop_duplicates()
    result['horizon'], result['exit_mode'] = 10, 'fixed'
    return result.sort_values(['ts_code', 'signal_date']).reset_index(drop=True)


def _points(events):
    work = events.copy()
    known = work.status.eq('closed') | work.status.eq('rejected') | work.status.str.startswith('open')
    if not known.all():
        raise ValueError('unexpected event status')
    work['open'] = work.status.str.startswith('open')
    work['filled'] = ~work.status.eq('rejected')
    work['dirty'] = work.reindex(columns=FLAGS, fill_value=False).fillna(False).any(axis=1)
    for slip in (10, 20):
        point = work[f'return_{slip}'].where(work.status.eq('closed'), work[f'mark_return_{slip}'])
        work[f'point_{slip}'] = point.where(~work.status.eq('rejected'), 0.)
        work[f'loss100_{slip}'] = work[f'point_{slip}'].where(~work.open, -1.)
    return work


def pair_outcomes(targets, matches, controls):
    work = targets.loc[targets.policy.isin(POLICIES)].copy()
    for frame, keys in ((work, ['policy', 'ts_code', 'signal_date']),
                        (matches, ['variant', 'ts_code', 'trade_date']),
                        (controls, ['ts_code', 'signal_date', 'horizon', 'exit_mode'])):
        if frame.duplicated(keys).any():
            raise ValueError('duplicate target, match or control key')
    points = _points(work)
    target_cols = ['status', 'entry_quantity', 'open', 'dirty', 'filled', 'point_10', 'point_20', 'loss100_10', 'loss100_20']
    result = points.loc[:, ['policy', 'ts_code', 'signal_date', *target_cols]].rename(
        columns={c: 'target_'+c for c in target_cols})
    result['variant'] = result.policy.str.removesuffix('_h10')
    result = result.merge(matches.rename(columns={'trade_date': 'signal_date'}),
        on=['ts_code', 'signal_date', 'variant'], how='left', validate='one_to_one')
    result['matched'] = result.matched.fillna(False).astype(bool)
    peer = _points(controls.loc[controls.horizon.eq(10) & controls.exit_mode.eq('fixed')])
    peer_cols = ['open', 'dirty', 'filled', 'point_10', 'point_20', 'loss100_10', 'loss100_20']
    for i in range(3):
        renamed = peer.loc[:, ['ts_code', 'signal_date', *peer_cols]].rename(
            columns={'ts_code': f'control_{i}', **{c: f'c{i}_{c}' for c in peer_cols}})
        result = result.merge(renamed, on=[f'control_{i}', 'signal_date'], how='left', validate='many_to_one')
    for c in ('point_10', 'point_20', 'loss100_10', 'loss100_20', 'filled'):
        values = result[[f'c{i}_{c}' for i in range(3)]]
        result['control_'+('fill_rate' if c == 'filled' else c)] = values.mean(axis=1, skipna=False)
    for c in ('point_10', 'point_20', 'loss100_10', 'loss100_20'):
        result['increment_'+c.replace('point_', '')] = result['target_'+c]-result['control_'+c]
    result['control_open'] = result[[f'c{i}_open' for i in range(3)]].fillna(False).any(axis=1)
    result['dirty_pair'] = result[['target_dirty', *[f'c{i}_dirty' for i in range(3)]]].fillna(False).any(axis=1)
    result['clean_pair'] = result.matched & result.control_point_10.notna() & ~result.dirty_pair & ~result.target_open & ~result.control_open
    return result.sort_values(['policy', 'signal_date', 'ts_code']).reset_index(drop=True)


def market_states(daily, calendar):
    dates = pd.DatetimeIndex(calendar)
    if dates.empty or dates.has_duplicates or not dates.is_monotonic_increasing:
        raise ValueError('invalid market calendar')
    work = daily.copy()
    work['trade_date'] = pd.to_datetime(work.trade_date)
    if work.trade_date.duplicated().any():
        raise ValueError('duplicate market date')
    work = work.set_index('trade_date').reindex(dates)
    work.index.name = 'trade_date'
    work['breadth_change5'] = work.breadth-work.breadth.shift(5)
    work['scene'] = np.where(work.breadth.gt(.5), 'high', 'low')+'__'+np.where(work.breadth_change5.gt(0), 'improving', 'nonimproving')
    work.loc[work.breadth.isna() | work.breadth_change5.isna(), 'scene'] = 'unknown'
    return work.reset_index()


def _mean(values):
    clean = pd.to_numeric(values, errors='raise').replace([np.inf, -np.inf], np.nan).dropna()
    return float(clean.mean()) if len(clean) else None


def _metrics(group):
    closed = group.loc[group.target_status.eq('closed')]
    net = closed.target_point_10
    losses, wins = net.loc[net < 0], net.loc[net > 0]
    paired = group.loc[group.increment_10.notna()]
    return dict(attempts=len(group), signal_days=group.signal_date.nunique(), closed_trades=len(closed),
        win_rate=_mean(net > 0), mean_net_10=_mean(net), mean_net_20=_mean(closed.target_point_20),
        median_net_10=float(net.median()) if len(net) else None,
        profit_factor=float(-wins.sum()/losses.sum()) if len(losses) else None,
        rejected=int(group.target_status.eq('rejected').sum()), unclosed=int(group.target_open.sum()),
        matched=int(group.matched.sum()), paired=len(paired), matching_coverage=_mean(group.matched),
        target_fill_rate=_mean(group.target_filled), control_fill_rate=_mean(paired.control_fill_rate),
        paired_target_10=_mean(paired.target_point_10), control_mean_10=_mean(paired.control_point_10),
        increment_10=_mean(group.increment_10), increment_20=_mean(group.increment_20),
        date_equal_increment_10=_mean(group.groupby('signal_date').increment_10.mean()),
        clean_pairs=int(group.clean_pair.sum()), clean_increment_10=_mean(group.loc[group.clean_pair, 'increment_10']),
        increment_loss100_10=_mean(group.increment_loss100_10), target_loss100_10=_mean(group.target_loss100_10))


def evaluate(events, calendar):
    rows, annual = [], []
    for policy in POLICIES:
        mother = events.loc[events.policy.eq(policy)]
        for scene in ('all', *SCENES, 'unknown'):
            part = mother if scene == 'all' else mother.loc[mother.scene.eq(scene)]
            row = dict(policy=policy, scene=scene, **_metrics(part))
            interval = block_interval(part, calendar, seed=20261025)
            row.update(ci_low=interval['low'], ci_high=interval['high'], p_value=interval['p_value'])
            positives = 0
            for year in range(2016, 2027):
                group = part.loc[pd.to_datetime(part.signal_date).dt.year.eq(year)]
                current = dict(policy=policy, scene=scene, year=year, **_metrics(group))
                annual.append(current)
                positives += int(2021 <= year <= 2025 and (current['increment_10'] or 0) > 0)
            row['positive_years_2021_2025'] = positives
            rows.append(row)
    for scenes, size in ((('all',), 3), (SCENES, 12)):
        family = [row for row in rows if row['scene'] in scenes]
        for row, p in zip(family, holm([r['p_value'] for r in family], family_size=size)):
            row['holm_p'] = p
    for row in rows:
        checks = dict(positive_absolute=(row['mean_net_10'] or 0) > 0,
            stress_positive=(row['mean_net_20'] or 0) > 0, increment_lower_positive=(row['ci_low'] or 0) > 0,
            holm_significant=row.get('holm_p', 1) < .05, sufficient_support=row['closed_trades'] >= 500 and row['signal_days'] >= 100,
            four_positive_years=row['positive_years_2021_2025'] >= 4, date_equal_positive=(row['date_equal_increment_10'] or 0) > 0,
            clean_positive=(row['clean_increment_10'] or 0) > 0)
        row['research_queue_pass'] = all(checks.values())
        row['goal_screen_pass'] = row['research_queue_pass'] and (row['win_rate'] or 0) >= .55 and (row['mean_net_10'] or 0) >= .02 and (row['profit_factor'] or 0) >= 1.5
    return pd.DataFrame(rows), pd.DataFrame(annual)


def _manifest_parts(root, source):
    if source['status'] != 'complete' or source.get('diagnostic_subset', False):
        raise ValueError('complete full input required')
    paths = []
    for part in source['parts']:
        path = root/part['path']
        if sha256_file(path) != part['sha256']:
            raise ValueError('source part drift: '+str(path))
        paths.append(str(path))
    return paths


def run(bundle, targets, cache, output):
    bundle, targets, cache, output = (Path(p).resolve() for p in (bundle, targets, cache, output))
    if output.exists():
        raise FileExistsError('fresh output required')
    source, target, old = [json.loads((p/'manifest.json').read_text(encoding='utf-8')) for p in (bundle, targets, cache)]
    if source['source_sha256'] != old['source_sha256'] or target['input_manifest_sha256'] != sha256_file(bundle/'manifest.json'):
        raise ValueError('source identities differ')
    features, labels, reused = [_manifest_parts(p, m) for p, m in ((bundle, source), (targets, target), (cache, old))]
    for name, digest in source['snapshot_hashes'].items():
        if sha256_file(bundle/name) != digest:
            raise ValueError('snapshot drift')
    identities = {str(p): sha256_file(p) for p in [bundle/'manifest.json', targets/'manifest.json', cache/'manifest.json',
        OUTPUT/'CONTROL-PROTOCOL.md', Path(__file__), ROOT/'core/strategy_two/matching.py',
        ROOT/'core/strategy_two/analysis.py', ROOT/'core/strategy_two/events.py', ROOT/'core/strategy_two/costs.py',
        ROOT/'config/quant/defaults.json']}
    for name, digest in {**source['code_hashes'], **source['dependencies']['current_hashes']}.items():
        path = ROOT/name
        if sha256_file(path) != digest:
            raise ValueError('frozen input/execution dependency drift: '+name)
        identities[str(path)] = digest
    for name, digest in target['code_hashes'].items():
        if sha256_file(ROOT/name) != digest:
            raise ValueError('target execution implementation drift')
    output.mkdir(parents=True)
    manifest = dict(status='running', phase='matching', source_identities=identities, parts=[], matching_parts=[],
        policies=list(POLICIES), primary='wave_confirm_h10', historical_exploratory=True, goal_complete=False,
        source_sha256=source['source_sha256'], evaluation_signal_end=source['evaluation_signal_end'],
        match_fields=FIELDS, caliper=.20, controls=3, bootstrap=dict(block_days=20, resamples=2000, seed=20261025),
        full_cost_resimulation_20bp=False, production_changed=False)
    _write_json(output/'manifest.json', manifest)
    started = time.monotonic()
    connection = duckdb.connect()
    try:
        connection.read_parquet(features).create_view('b1')
        connection.read_parquet(reused).create_view('old')
        mismatch = connection.execute('''SELECT count(*) FROM b1 b FULL OUTER JOIN old o USING(ts_code,trade_date)
            WHERE b.ts_code IS NULL OR o.ts_code IS NULL OR b.close IS DISTINCT FROM o.close
            OR b.continuous_close IS DISTINCT FROM o.continuous_close
            OR b.research_eligible IS DISTINCT FROM o.research_eligible''').fetchone()[0]
        if mismatch:
            raise ValueError('cached quote/eligibility identity mismatch: '+str(mismatch))
        connection.execute('''CREATE VIEW features AS SELECT b.ts_code,b.trade_date,b.research_eligible,
            b.legacy_v2,b.preparation,b.wave_confirm,o.trend20,o.vol20,o.liquidity20
            FROM b1 b JOIN old o USING(ts_code,trade_date)''')
        calendar = [pd.Timestamp(d).date() for d in source['calendar']]
        cutoff = pd.Timestamp(source['evaluation_signal_end']).date()
        daily = connection.execute('SELECT trade_date,avg(CAST(trend20>0 AS DOUBLE)) breadth FROM features WHERE research_eligible GROUP BY trade_date ORDER BY trade_date').df()
        market = market_states(daily, calendar)
        market.to_parquet(output/'market.parquet', index=False)
        for year in range(2016, 2027):
            data = connection.execute('SELECT * FROM features WHERE research_eligible AND year(trade_date)=? AND trade_date<=? ORDER BY trade_date,ts_code', [year, cutoff]).df()
            data['trade_date'] = pd.to_datetime(data.trade_date).dt.date
            pieces = []
            for _, day in data.groupby('trade_date', sort=True):
                for variant in VARIANTS:
                    if day[variant].any():
                        pieces.append(match_day(day, variant))
            if pieces:
                table = pd.concat(pieces, ignore_index=True)
                path = output/f'matches-{year}.parquet'
                table.to_parquet(path, index=False)
                manifest['matching_parts'].append(dict(path=path.name, rows=len(table), sha256=sha256_file(path)))
            _write_json(output/'manifest.json', manifest)
            print(json.dumps(dict(phase='b1_matches', year=year)), flush=True)
        # Freeze every match before opening target/control outcome columns.
        manifest['phase'] = 'controls'
        manifest['matching_frozen'] = True
        _write_json(output/'matching-freeze.json', dict(matching_parts=manifest['matching_parts'], source_identities=identities))
        manifest['matching_freeze_sha256'] = sha256_file(output/'matching-freeze.json')
        matching = pd.concat([pd.read_parquet(output/p['path']) for p in manifest['matching_parts']], ignore_index=True)
        all_targets = connection.read_parquet(labels).filter('signal_date <= DATE \''+str(cutoff)+'\'').df()
        all_targets['signal_date'] = pd.to_datetime(all_targets.signal_date).dt.date
        requests = control_requests(all_targets, matching)
        requests.to_parquet(output/'control-requests.parquet', index=False)
        manifest['requests'] = len(requests)
        _write_json(output/'manifest.json', manifest)
        by_code = dict(tuple(requests.groupby('ts_code', sort=False)))
        actions = pd.read_parquet(bundle/'actions.parquet')
        actions_by_code = dict(tuple(actions.groupby('ts_code', sort=False)))
        master = pd.read_parquet(bundle/'master.parquet')
        delist = {r.ts_code: None if pd.isna(r.delist_date) else pd.Timestamp(r.delist_date).date() for r in master.itertuples(index=False)}
        for index, path in enumerate(features):
            data = pd.read_parquet(path)
            rows = []
            for code, stock in data.groupby('ts_code', sort=True):
                if code not in by_code:
                    continue
                replay = StockReplay(stock, calendar, actions_by_code.get(code), delist_date=delist.get(code))
                rows.extend(replay.event(task.signal_date, horizon=10, exit_mode='fixed') for task in by_code[code].itertuples(index=False))
            if rows:
                path = output/f'controls-{index:04d}.parquet'
                pd.DataFrame(rows).to_parquet(path, index=False)
                manifest['parts'].append(dict(path=path.name, rows=len(rows), sha256=sha256_file(path)))
            _write_json(output/'manifest.json', manifest)
            print(json.dumps(dict(phase='b1_controls', parts=index+1, rows=sum(p['rows'] for p in manifest['parts']), seconds=round(time.monotonic()-started, 2))), flush=True)
        if sum(p['rows'] for p in manifest['parts']) != len(requests):
            raise ValueError('control request mass mismatch')
        controls = pd.concat([pd.read_parquet(output/p['path']) for p in manifest['parts']], ignore_index=True)
        paired = pair_outcomes(all_targets, matching, controls)
        market['signal_date'] = pd.to_datetime(market.trade_date).dt.date
        paired = paired.merge(market[['signal_date', 'scene', 'breadth', 'breadth_change5']], on='signal_date', how='left', validate='many_to_one')
        summary, annual = evaluate(paired, [d for d in calendar if d <= cutoff])
        paired.to_parquet(output/'paired-events.parquet', index=False)
        summary.to_csv(output/'summary.csv', index=False)
        annual.to_csv(output/'annual.csv', index=False)
        if sha256_file(output/'matching-freeze.json') != manifest['matching_freeze_sha256']:
            raise ValueError('matching freeze drift')
        for name, digest in identities.items():
            if sha256_file(Path(name)) != digest:
                raise ValueError('input/code/protocol changed during study')
        names = ('market.parquet', 'control-requests.parquet', 'paired-events.parquet', 'summary.csv', 'annual.csv')
        manifest.update(status='complete', phase='complete', elapsed_seconds=round(time.monotonic()-started, 3),
            output_hashes={n: sha256_file(output/n) for n in names}, control_status_counts=controls.status.value_counts().to_dict(),
            target_attempts=len(paired), research_queue_pass=int(summary.research_queue_pass.sum()),
            goal_screen_pass=int(summary.goal_screen_pass.sum()), cached_quote_eligibility_identity=True)
        _write_json(output/'manifest.json', manifest)
        return manifest
    except Exception as error:
        manifest.update(status='failed', error=f'{type(error).__name__}: {error}')
        _write_json(output/'manifest.json', manifest)
        raise
    finally:
        connection.close()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--bundle', type=Path, default=ROOT/'data/strategy_three/2026-10-25-b1-v1')
    parser.add_argument('--targets', type=Path, default=OUTPUT/'events-v1')
    parser.add_argument('--cache', type=Path, default=ROOT/'data/strategy_two/2026-10-22-brick-v1')
    parser.add_argument('--output', type=Path, default=OUTPUT/'controls-v1')
    args = parser.parse_args()
    result = run(args.bundle, args.targets, args.cache, args.output)
    print(json.dumps({k: result[k] for k in ('status', 'requests', 'target_attempts', 'research_queue_pass', 'goal_screen_pass', 'elapsed_seconds')}), flush=True)
