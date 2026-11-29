"""Frozen, label-free B2/B3 opportunities; no economic outcome computation."""
import argparse
from collections import Counter
from datetime import date
import json
from pathlib import Path
import time

import duckdb
import pandas as pd

from core.strategy_three.b23_signals import B2_CONDITIONS, B3_CONDITIONS, build_b23
from core.strategy_three.calendar_study import checked_parts
from core.strategy_three.strict12_baseline import verify_baseline
from core.strategy_three.study import OUTPUT
from core.strategy_two.inputs import ROOT, _write_json, sha256_file

QCOLS = ['ts_code', 'trade_date', 'continuous_open', 'continuous_high', 'continuous_low',
    'continuous_close', 'volume_shares', 'white_line', 'yellow_line', 'j_value',
    'is_entry_eligible', 'is_tradable', 'research_eligible', 'is_st_approx']
SCOLS = ['ts_code', 'trade_date', 'strict12_proxy', 'c12_risk', 'prior_volume5', 'daily_return']
CUTOFF = date(2026, 7, 3)


def validate_part_layout(signals, warmups, quotes, contexts):
    if len(signals) != 55 or len(warmups) != 55 or len(quotes) != 55 or not contexts:
        raise ValueError('expected 55 aligned stock batches and nonempty independently partitioned context')


def freeze(output, manifest):
    base = verify_baseline()
    parent_root = ROOT / base['reference_run']
    parent_path = parent_root / 'manifest.json'
    parent = json.loads(parent_path.read_text(encoding='utf-8'))
    ids = dict(parent['source_identities'])
    for p, h in ids.items():
        assert sha256_file(p) == h, p
    _, signals = checked_parts(parent_root, 'input_parts', ids)
    _, warmups = checked_parts(parent_root, 'warmup_parts', ids)
    context, contexts = checked_parts(OUTPUT / 'entry-quality-v2', 'context_parts', ids)
    validate_part_layout(signals, warmups, parent['quote_parts'], contexts)
    for p in (Path(__file__), Path(__file__).with_name('b23_signals.py'),
              OUTPUT / 'B23-CENSUS-PROTOCOL.md', OUTPUT / 'B23-KNOWLEDGE-REVIEW.md',
              ROOT / 'core/quant/factors/zg_b2.py'):
        ids[str(p)] = sha256_file(p)
    knowledge = ROOT.parent / 'ZGFinanaceAgent'
    for relative in ('docs/少妇战法.md', 'wiki/system/少妇战法.md', 'wiki/system/仓位管理.md'):
        p = knowledge / relative
        ids[str(p)] = sha256_file(p)
    manifest.update(source_identities=ids, parent_manifest=str(parent_path),
        calendar=parent['calendar'], quote_parts=parent['quote_parts'], signal_parts=signals,
        warmup_parts=warmups, context_parts=contexts, occurrence_parts=[], setup_parts=[], funnel={})
    _write_json(output / 'input-freeze.json', dict(source_identities=ids, quote_parts=parent['quote_parts'],
        signal_parts=signals, warmup_parts=warmups, context_parts=contexts,
        outcomes_read=False, economic_events_computed=False))
    manifest['input_freeze_sha256'] = sha256_file(output / 'input-freeze.json')
    _write_json(output / 'manifest.json', manifest)


def sector_context(output, manifest):
    con = duckdb.connect()
    con.execute('SET threads=4')
    con.execute("SET memory_limit='3GB'")
    try:
        for name, paths in [('q', manifest['quote_parts']), ('s', manifest['signal_parts']), ('c', manifest['context_parts'])]:
            con.read_parquet(paths).create_view(name)
        assert con.execute('SELECT count(*) FROM q JOIN s USING(ts_code,trade_date) JOIN c USING(ts_code,trade_date)').fetchone()[0] == 7570683
        table = con.execute('''SELECT q.trade_date,c.industry,count(*) industry_count,
            avg(s.daily_return) industry_mean_return,avg(CASE WHEN s.daily_return>0 THEN 1.0 ELSE 0.0 END) industry_up_share
            FROM q JOIN s USING(ts_code,trade_date) JOIN c USING(ts_code,trade_date)
            WHERE q.is_entry_eligible AND q.is_tradable AND q.research_eligible AND NOT q.is_st_approx
            AND isfinite(s.daily_return) AND c.industry IS NOT NULL AND c.industry<>''
            AND q.trade_date<=DATE '2026-07-03' GROUP BY q.trade_date,c.industry ORDER BY q.trade_date,c.industry''').df()
        table['trade_date'] = pd.to_datetime(table.trade_date).dt.date
        table.to_parquet(output / 'sector-context.parquet', index=False)
        manifest['sector_context_sha256'] = sha256_file(output / 'sector-context.parquet')
        manifest['sector_rows'] = len(table)
        return table
    finally:
        con.close()


def compute(output, manifest, sectors):
    days = [date.fromisoformat(d) for d in manifest['calendar']]
    position = {d: i for i, d in enumerate(days)}
    last = max(i for i, d in enumerate(days) if d <= CUTOFF)
    totals, funnel = Counter(), Counter()
    context_connection = duckdb.connect()
    context_connection.read_parquet(manifest['context_parts']).create_view('industry_context')
    for number, qp in enumerate(manifest['quote_parts']):
        quotes = pd.read_parquet(qp, columns=QCOLS)
        signals = pd.read_parquet(manifest['signal_parts'][number], columns=SCOLS)
        context_connection.register('batch_codes', quotes[['ts_code']].drop_duplicates())
        contexts = context_connection.execute('''SELECT ts_code,trade_date,industry FROM industry_context
            WHERE ts_code IN (SELECT ts_code FROM batch_codes)''').df()
        history = pd.read_parquet(manifest['warmup_parts'][number], columns=['ts_code', 'trade_date', 'continuous_high', 'volume_shares'])
        for f in (quotes, signals, contexts, history):
            f['trade_date'] = pd.to_datetime(f.trade_date).dt.date
        frame = quotes.merge(signals, on=['ts_code', 'trade_date'], validate='one_to_one')
        frame = frame.merge(contexts, on=['ts_code', 'trade_date'], validate='one_to_one')
        frame = frame.merge(sectors, on=['trade_date', 'industry'], how='left', validate='many_to_one')
        assert len(frame) == len(quotes)
        totals['quote_rows'] += len(frame)
        warm = dict(tuple(history.groupby('ts_code', sort=False)))
        rows, setups = [], []
        for code, stock in frame.groupby('ts_code', sort=True):
            stock = stock.reset_index(drop=True)
            mask = stock.strict12_proxy & stock.trade_date.le(CUTOFF)
            if not mask.any():
                eligible = (stock.is_entry_eligible & stock.is_tradable & stock.research_eligible & ~stock.is_st_approx
                    & stock.c12_risk & stock.trade_date.le(CUTOFF)).fillna(False)
                for mode in ('b2', 'b3'):
                    funnel[f'{mode}:eligible'] += int(eligible.sum())
                continue
            result = build_b23(stock, days, history=warm.get(code))
            for mode, conditions in (('b2', B2_CONDITIONS), ('b3', B3_CONDITIONS)):
                cumulative = pd.Series(True, index=result.index)
                for condition in conditions:
                    cumulative &= result[condition].fillna(False)
                    funnel[f'{mode}:{condition}'] += int(cumulative.sum())
                hits = result.loc[result[f'{mode}_hit']].copy()
                hits['mode'] = mode
                rows.append(hits)
                totals[mode] += len(hits)
            parent = stock.loc[mask, ['ts_code', 'trade_date']].rename(columns={'trade_date': 'setup_date'}).copy()
            parent['has_b2'] = parent.setup_date.isin(result.loc[result.b2_hit, 'b2_setup_date'])
            parent['has_b3'] = parent.setup_date.isin(result.loc[result.b3_hit, 'b3_setup_date'])
            parent['b2_window_incomplete'] = [position[d] + 3 > last for d in parent.setup_date]
            parent['b3_window_incomplete'] = [position[d] + 23 > last for d in parent.setup_date]
            totals['setups'] += len(parent)
            totals['parents_with_b2'] += int(parent.has_b2.sum())
            totals['parents_with_b3'] += int(parent.has_b3.sum())
            setups.append(parent)
        for label, pieces, registry in (('occurrences', rows, 'occurrence_parts'), ('setups', setups, 'setup_parts')):
            if pieces:
                table = pd.concat(pieces, ignore_index=True)
                path = output / f'{label}-{number:04d}.parquet'
                table.to_parquet(path, index=False)
                manifest[registry].append(dict(path=path.name, rows=len(table), sha256=sha256_file(path)))
        manifest.update(counts=dict(totals), funnel=dict(funnel))
        _write_json(output / 'manifest.json', manifest)
        if (number + 1) % 10 == 0:
            print(json.dumps(dict(phase='b23_census', parts=number + 1, counts=dict(totals))), flush=True)
    context_connection.close()
    assert totals['quote_rows'] == 7570683 and totals['setups'] == 2797
    occurrences = pd.concat([pd.read_parquet(output / p['path']) for p in manifest['occurrence_parts']], ignore_index=True)
    setups = pd.concat([pd.read_parquet(output / p['path']) for p in manifest['setup_parts']], ignore_index=True)
    assert not occurrences.duplicated(['mode', 'ts_code', 'trade_date']).any()
    assert not setups.duplicated(['ts_code', 'setup_date']).any()
    occurrences['year'] = pd.to_datetime(occurrences.trade_date).dt.year
    occurrences.groupby(['mode', 'year']).agg(signals=('ts_code', 'size'), stocks=('ts_code', 'nunique'),
        dates=('trade_date', 'nunique')).reset_index().to_csv(output / 'annual-coverage.csv', index=False)
    _write_json(output / 'coverage.json', dict(counts=dict(totals),
        setup_without_b2=int((~setups.has_b2).sum()), setup_without_b3=int((~setups.has_b3).sum()),
        b2_window_incomplete=int(setups.b2_window_incomplete.sum()), b3_window_incomplete=int(setups.b3_window_incomplete.sum()),
        new_economic_outcomes_computed=False))


def run(output):
    output = Path(output).resolve()
    if output.exists():
        raise FileExistsError('fresh B2/B3 census output required')
    output.mkdir(parents=True)
    start = time.monotonic()
    m = dict(status='running', phase='freeze', baseline_id='strategy03.strict12.v1',
        b2_id='user6-strict12-v1', b3_id='breakout20-sector-v1', entry_rules_changed=False,
        new_economic_outcomes_computed=False, production_changed=False, historical_exploratory=True, goal_complete=False)
    _write_json(output / 'manifest.json', m)
    try:
        freeze(output, m)
        sectors = sector_context(output, m)
        m['phase'] = 'census'
        compute(output, m, sectors)
        verify_baseline()
        for p, h in m['source_identities'].items():
            assert sha256_file(p) == h, p
        m.update(status='complete', phase='label_free_complete', elapsed_seconds=time.monotonic() - start,
            artifacts={p.name: sha256_file(p) for p in output.iterdir() if p.is_file() and p.name != 'manifest.json'})
        _write_json(output / 'manifest.json', m)
        print(json.dumps(m['counts']), flush=True)
    except Exception as exc:
        m.update(status='failed', error=f'{type(exc).__name__}: {exc}')
        _write_json(output / 'manifest.json', m)
        raise


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--output', type=Path, default=OUTPUT / 'b23-census-v1')
    run(parser.parse_args().output)
