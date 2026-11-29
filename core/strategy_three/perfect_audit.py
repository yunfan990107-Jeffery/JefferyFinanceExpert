"""Second implementation of the registered conditions plus event-ledger audit."""
import argparse
from collections import Counter
from datetime import date
import json
from pathlib import Path

import duckdb
import numpy as np
import pandas as pd

from core.strategy_three.exit_audit import audit_event
from core.strategy_three.perfect_signals import CONDITIONS, COHORTS, NEW_SIGNALS
from core.strategy_three.study import metrics
from core.strategy_two.inputs import sha256_file, _write_json


def ema(values, span):
    answer = np.empty(len(values), dtype=float)
    weight = 2. / (span + 1)
    answer[0] = values[0]
    for i in range(1, len(values)):
        answer[i] = answer[i - 1] * (1 - weight) + values[i] * weight
    return answer


def independent_shapes(w, t, p, l):
    v, c, o, h, low = [w[k].to_numpy(float) for k in
        ('volume_shares', 'continuous_close', 'continuous_open', 'continuous_high', 'continuous_low')]
    returns = w.close.to_numpy(float) / w.pre_close.to_numpy(float) - 1
    avg5 = lambda k: np.mean(v[k - 5:k]) if k >= 5 else np.nan
    avg20 = lambda k: np.mean(v[k - 20:k]) if k >= 20 else np.nan
    up = [k for k in range(l, p + 1) if returns[k] > 0]
    upv = np.mean(v[up]) if up else np.nan
    first = p - l + 1 >= 5 and h[p] >= 1.10 * low[l] and abs(low[l] / w.yellow_line.iloc[l] - 1) <= .05
    first = first and upv >= avg5(l) * 1.5 and np.mean(v[p + 1:t + 1]) <= upv * .6
    bear = [k for k in range(max(0, t - 60), t - 9)
            if returns[k] <= -.03 and c[k] < o[k] and v[k] >= 2 * avg20(k)]
    second = bool(bear and (max(h[t - 9:t + 1]) - min(low[t - 9:t + 1])) <= .15 * c[t]
                  and v[t] <= .4 * v[bear[-1]])
    bull = [k for k in range(max(0, t - 40), t - 9)
            if returns[k] >= .03 and c[k] > o[k] and v[k] >= 2 * avg20(k)]
    bodies = c[t - 19:t + 1] - o[t - 19:t + 1]
    third = bool(bull and (max(h[t - 19:t + 1]) - min(low[t - 19:t + 1])) <= .12 * c[t]
        and sum(max(0., b) for b in bodies) >= 1.5 * sum(max(0., -b) for b in bodies)
        and abs(c[t] / w.white_line.iloc[t] - 1) <= .03 and v[t] <= .5 * v[bull[-1]])
    limit = [k for k in range(max(0, t - 30), t - 1)
             if abs(w.close.iloc[k] - w.up_limit.iloc[k]) <= .005 + 1e-12 and v[k] <= avg5(k)]
    fourth = bool(limit and min(low[limit[-1] + 1:t + 1]) > low[limit[-1]]
                  and np.mean(v[limit[-1] + 1:t + 1]) <= .7 * v[limit[-1]])
    return [bool(v) for v in (first, second, third, fourth)]


def verify_signal_stock(current, history, actual):
    w = pd.concat([history, current], ignore_index=True)
    start = len(history)
    c, o, high, low, v = [w[k].to_numpy(float) for k in
        ('continuous_close', 'continuous_open', 'continuous_high', 'continuous_low', 'volume_shares')]
    p5 = pd.Series(v).shift(1).rolling(5).mean().to_numpy()
    p20 = pd.Series(v).shift(1).rolling(20).mean().to_numpy()
    p4 = pd.Series(v).shift(1).rolling(4).min().to_numpy()
    ret = w.close.to_numpy(float) / w.pre_close.to_numpy(float) - 1
    ret60 = np.full(len(w), np.nan)
    ret60[60:] = c[60:] / c[:-60] - 1
    dif = ema(c, 12) - ema(c, 26)
    dea = ema(dif, 9)
    for name, expected in [('prior_volume5', p5), ('prior_volume20', p20),
                           ('prior_min_volume4', p4), ('return60', ret60),
                           ('macd_dif', dif), ('macd_dea', dea)]:
        assert np.allclose(actual[name], expected[start:], rtol=1e-10, atol=1e-8, equal_nan=True), name
    matrix = np.column_stack([
        w.white_line.to_numpy() > w.yellow_line.to_numpy(), c > w.yellow_line.to_numpy(),
        w.j_value.to_numpy() < 16, (ret >= -.02 - 1e-12) & (ret <= .018 + 1e-12),
        (w.high.to_numpy() - w.low.to_numpy()) / w.pre_close.to_numpy() <= .04 + 1e-12,
        w.close.to_numpy() > w.open.to_numpy(), high - np.maximum(c, o) <= np.abs(c - o) * 1.5 + 1e-12,
        (v < .8 * p5) | (v <= p4), np.zeros(len(w), dtype=bool), dif > dea, ret60 < .5,
        w.risk_proxy.fillna(False).to_numpy(bool) & w.research_eligible.fillna(False).to_numpy(bool)
        & w.is_tradable.fillna(False).to_numpy(bool) & ~w.is_st_approx.fillna(True).to_numpy(bool)])
    shapes = np.zeros((len(w), 4), dtype=bool)
    for t in range(start, len(w)):
        if t < 3 or not matrix[t, :8].all():
            continue
        candidates = range(max(0, t - 40), t - 1)
        p = max(candidates, key=lambda k: (high[k], k))
        if t - p > 20 or p == 0:
            continue
        l = min(range(max(0, p - 40), p), key=lambda k: (low[k], k))
        matrix[t, 8] = min(low[p + 1:t + 1]) > low[l] and c[t] < high[p]
        if matrix[t].all():
            shapes[t] = independent_shapes(w, t, p, l)
    for i, name in enumerate(CONDITIONS):
        assert np.array_equal(actual[name].to_numpy(bool), matrix[start:, i]), name
    strict = matrix[start:].all(axis=1)
    assert np.array_equal(actual.strict12_proxy.to_numpy(bool), strict), 'strict12'
    for i in range(4):
        assert np.array_equal(actual[f'perfect{i + 1}'].to_numpy(bool), shapes[start:, i]), f'perfect{i + 1}'
    assert np.array_equal(actual.perfect_union.to_numpy(bool), shapes[start:].any(axis=1)), 'union'


def run(output):
    output = Path(output).resolve()
    m = json.loads((output / 'manifest.json').read_text(encoding='utf-8'))
    assert m['status'] == 'complete' and len(m['input_parts']) == 55
    assert sha256_file(output / 'input-freeze.json') == m['input_freeze_sha256']
    freeze = json.loads((output / 'input-freeze.json').read_text(encoding='utf-8'))
    assert freeze['outcomes_read'] is False
    for name, digest in m['source_identities'].items():
        assert sha256_file(Path(name)) == digest, name
    for field in ('input_parts', 'warmup_parts', 'event_parts'):
        for part in m[field]:
            assert sha256_file(output / part['path']) == part['sha256']
    for name, digest in m['output_hashes'].items():
        assert sha256_file(output / name) == digest
    con = duckdb.connect(str(Path(m['source_bundle']).parents[1] / 'quant/quant.duckdb'), read_only=True)
    rows, signal_totals, funnels, event_frames = 0, Counter(), Counter(), []
    event_paths = {Path(p['path']).name: output / p['path'] for p in m['event_parts']}
    try:
        for number, part in enumerate(m['input_parts']):
            q = pd.read_parquet(m['quote_parts'][number])
            s = pd.read_parquet(output / part['path'])
            h = pd.read_parquet(output / m['warmup_parts'][number]['path'])
            for f in (q, s, h):
                f['trade_date'] = pd.to_datetime(f.trade_date).dt.date
            assert len(q) == len(s) and not s.duplicated(['ts_code', 'trade_date']).any()
            con.register('s', s)
            con.register('h', h)
            assert con.execute('''SELECT count(*) FROM h LEFT JOIN raw_daily d USING(ts_code,trade_date)
                LEFT JOIN raw_adj_factor a USING(ts_code,trade_date)
                WHERE d.ts_code IS NULL OR abs(h.continuous_close-d.close*a.adj_factor)>1e-8
                OR abs(h.volume_shares-d.vol*100)>1e-6 OR h.trade_date>=DATE '2016-01-04' ''').fetchone()[0] == 0
            # Separate deterministic snapshot implementation; no risk_context call.
            mismatch = con.execute('''WITH statements AS (
                SELECT * FROM raw_fina_indicator QUALIFY row_number() OVER (
                    PARTITION BY ts_code,ann_date ORDER BY end_date DESC,update_flag ASC)=1
                ) SELECT count(*) FROM s ASOF LEFT JOIN statements f
                    ON s.ts_code=f.ts_code AND s.trade_date>f.ann_date
                WHERE s.ann_date IS DISTINCT FROM f.ann_date
                   OR s.end_date IS DISTINCT FROM f.end_date OR s.q_roe IS DISTINCT FROM f.q_roe
                   OR s.debt_to_assets IS DISTINCT FROM f.debt_to_assets
                   OR s.risk_proxy IS DISTINCT FROM coalesce(f.q_roe>0 AND isfinite(f.q_roe)
                       AND f.debt_to_assets>=0 AND f.debt_to_assets<100 AND isfinite(f.debt_to_assets)
                       AND date_diff('day',f.ann_date,s.trade_date)<=550,false)''').fetchone()[0]
            assert mismatch == 0, 'financial ASOF/proxy'
            q = q.merge(s[['ts_code', 'trade_date', 'risk_proxy']], on=['ts_code', 'trade_date'], validate='one_to_one')
            smap, hmap = dict(tuple(s.groupby('ts_code'))), dict(tuple(h.groupby('ts_code')))
            for code, stock in q.groupby('ts_code', sort=True):
                verify_signal_stock(stock.reset_index(drop=True), hmap.get(code, stock.iloc[:0]), smap[code].reset_index(drop=True))
            eligible = s.loc[s.trade_date <= date(2026, 7, 3)]
            flag = np.ones(len(eligible), dtype=bool)
            for c in CONDITIONS:
                flag &= eligible[c].to_numpy(bool)
                funnels[c] += int(flag.sum())
            for c in COHORTS:
                signal_totals[c] += int(eligible[c].sum())
            assert (s.risk_four == (s.strict_four & s.c12_risk)).all()
            rows += len(s)
            event_path = event_paths.get(f'events-{number:04d}.parquet')
            if event_path is not None:
                events = pd.read_parquet(event_path)
                for f in ('signal_date', 'entry_date', 'exit_date'):
                    events[f] = pd.to_datetime(events[f]).dt.date
                quotes = {(c, d): b for c, g in q.groupby('ts_code') for d, b in zip(g.trade_date, g.to_dict('records'))}
                for event in events.to_dict('records'):
                    audit_event(event)
                    assert bool(smap[event['ts_code']].set_index('trade_date').loc[event['signal_date'], event['cohort']])
                    for fill in list(event.get('ledger', [])):
                        bar = quotes[(event['ts_code'], pd.Timestamp(fill['trade_date']).date())]
                        assert abs(fill['raw_price'] - bar['open']) < 1e-8
                event_frames.append(events)
            print('verified perfect input/event part', number + 1, flush=True)
    finally:
        con.close()
    assert rows == 7_570_683 and dict(signal_totals) == m['signal_counts'] and dict(funnels) == m['funnel']
    events = pd.concat(event_frames, ignore_index=True)
    assert len(events) == m['event_count']
    for (cohort, policy, code), group in events.groupby(['cohort', 'policy', 'ts_code']):
        group = group.sort_values('signal_date')
        busy = None
        for e in group.itertuples():
            assert busy is None or e.signal_date >= busy, 'overlapping same-stock holding'
            if e.entry_date is not None and not pd.isna(e.entry_date):
                busy = e.exit_date if e.status == 'closed' else date.max
    summary = pd.read_csv(output / 'summary.csv')
    assert len(summary) == 18
    for row in summary.to_dict('records'):
        subset = events.loc[events.cohort.eq(row['cohort']) & events.policy.eq(row['policy'])]
        got = metrics(subset)
        for field, value in got.items():
            assert (pd.isna(row[field]) if value is None else np.isclose(row[field], value, equal_nan=True)), field
        count = m['counts'][f"{row['cohort']}:{row['policy']}"]
        assert count['attempts'] == len(subset)
        assert count['raw_signals'] == signal_totals[row['cohort']]
        assert count['attempts'] + count['held_skips'] == count['raw_signals']
    result = dict(status='passed', rows=rows, events=len(events), parts=55,
        source_manifest_sha256=sha256_file(output / 'manifest.json'), verifier_sha256=sha256_file(Path(__file__)),
        checks=['source/part hashes', 'raw warmup identity', 'financial strict ASOF',
                'manual EMA/12 conditions', 'four shapes', 'funnel/census',
                'event cash/rights', 'raw fills', 'signal qualification', 'holding dedup', 'summary'])
    _write_json(output.parent / 'PERFECT-B1-VALIDATION.json', result)
    return result


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('output', type=Path)
    run(parser.parse_args().output)
