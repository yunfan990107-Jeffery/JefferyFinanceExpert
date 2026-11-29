"""Second implementation of joins/windows and B2, independent of labels.py."""
from datetime import date
import importlib.util
from pathlib import Path
import time

import numpy as np
import pandas as pd

from core.strategy_resonance.inputs import OUTPUT, THREE, read_json, verify_ids
from core.strategy_two.inputs import _write_json, sha256_file

RAW = ['ts_code', 'trade_date', 'open', 'high', 'low', 'close', 'pre_close', 'volume_shares',
       'continuous_high', 'continuous_low', 'continuous_close']


def old_independent():
    path = THREE/'verify_b2_image_inputs.py'
    spec = importlib.util.spec_from_file_location('resonance_independent_b2_arithmetic', path)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def independent_image(stock, history):
    helpers = old_independent()
    full = pd.concat([history[RAW], stock[RAW]], ignore_index=True)
    v, close, op = (full[c].to_numpy(float) for c in ('volume_shares', 'close', 'open'))
    bull, bear = close > op, close < op
    bv = helpers.rolling(np.where(bull, v, 0.), 50, np.sum)
    rv = helpers.rolling(np.where(bear, v, 0.), 50, np.sum)
    ratio = np.divide(rv, bv, out=np.full(len(full), np.nan), where=bv > 0)
    maximum = helpers.rolling(v, 35, np.max)
    nonbull = helpers.rolling(np.where(bull, 0., v), 35, np.max)
    complete = helpers.rolling((np.isfinite(v) & (v >= 0)).astype(int), 50, np.sum) == 50
    j = helpers.independent_j(full)
    prior_j, prior_v = np.r_[np.nan, j[:-1]], np.r_[np.nan, v[:-1]]
    a = slice(len(history), None)
    yesterday = stock.pre_close.to_numpy(float)
    flags = [stock.is_entry_eligible & stock.is_tradable & stock.research_eligible & ~stock.is_st_approx,
        (yesterday > 0) & (close[a]/yesterday-1 >= .04-1e-12), j[a] <= 55+1e-9,
        prior_j[a] <= 12+1e-9,
        (prior_v[a] > 0) & (np.divide(v[a], prior_v[a], out=np.zeros(len(stock)), where=prior_v[a] > 0) >= 1.3-1e-12),
        (yesterday > 0) & ((stock.high.to_numpy(float)-close[a])/yesterday <= .02+1e-12),
        complete[a] & (ratio[a] <= .9+1e-12), maximum[a] > nonbull[a],
        stock.continuous_close.to_numpy(float) > stock.yellow_line.to_numpy(float),
        stock.white_line.to_numpy(float) > stock.yellow_line.to_numpy(float)]
    return np.logical_and.reduce([np.asarray(f, dtype=bool) for f in flags])


def explicit_recent(mapping, now, n):
    found = [i for i in range(max(0, now-n), now) if mapping.get(i, False) is True]
    if found:
        return True, max(found)
    if now < n or any(mapping.get(i, False) is None for i in range(now-n, now)):
        return None, None
    return False, None


def nullable(value):
    return None if pd.isna(value) else bool(value)


def all_three(*values):
    if False in values:
        return False
    return None if None in values else True


def run(output=OUTPUT/'census-v1'):
    from core.quant.factors.zg_brick import _compute_brick_core
    started = time.monotonic()
    output = Path(output)
    m = read_json(output/'manifest.json')
    assert m['status'] == 'complete' and not m['new_economic_outcomes_computed']
    verify_ids(m['source_identities'])
    for p, h in m['artifacts'].items():
        assert sha256_file(output/p) == h, p
    saved = pd.read_parquet(output/'signal_labels.parquet')
    saved['trade_date'] = pd.to_datetime(saved.trade_date).dt.date
    assert len(saved) == 54075 and not saved.duplicated(['ts_code', 'trade_date']).any()
    wanted = set(saved.ts_code)
    calendar = [date.fromisoformat(d) for d in m['calendar']]
    ordinal = {d: i for i, d in enumerate(calendar)}
    checked_rows = b2_rows = 0
    for number, qp in enumerate(m['quote_parts']):
        q = pd.read_parquet(qp)
        q['trade_date'] = pd.to_datetime(q.trade_date).dt.date
        history = pd.read_parquet(m['warmup_parts'][number], columns=RAW)
        strict = pd.read_parquet(m['signal_parts'][number], columns=['ts_code', 'trade_date', 'strict12_proxy'])
        old = pd.read_parquet(m['old_b3_parts'][number])
        for f in (history, strict, old):
            f['trade_date'] = pd.to_datetime(f.trade_date).dt.date
        merged = q.merge(strict, on=['ts_code', 'trade_date'], validate='one_to_one')
        old_keys = set(zip(old.loc[old['mode'].eq('b3')].ts_code, old.loc[old['mode'].eq('b3')].trade_date))
        warm = dict(tuple(history.groupby('ts_code', sort=False)))
        for code, stock in merged.groupby('ts_code', sort=False):
            if code not in wanted:
                continue
            stock = stock.reset_index(drop=True)
            past = warm.get(code, stock.iloc[:0])[RAW]
            full = pd.concat([past, stock[RAW]], ignore_index=True)
            bricks = _compute_brick_core(full.continuous_high, full.continuous_low, full.continuous_close, 4, 4, 6, 4.)
            image = independent_image(stock, past)
            b2_rows += len(stock)
            mapping = {}
            for k, row in enumerate(stock.itertuples()):
                offset = k+len(past)
                valid = row.observed_history >= 114
                mapping[ordinal[row.trade_date]] = dict(red=bool(bricks.is_red.iloc[offset]) if valid else None,
                    flip=bool(bricks.green_to_red.iloc[offset]) if valid else None,
                    b1=bool(row.strict12_proxy), b2=bool(image[k]),
                    b3=(code, row.trade_date) in old_keys if row.trade_date <= date(2026, 7, 3) else None)
            maps = {key: {i: r[key] for i, r in mapping.items()} for key in ('flip', 'b1', 'b2', 'b3')}
            for row in saved.loc[saved.ts_code.eq(code)].to_dict('records'):
                now = ordinal[row['trade_date']]
                current = mapping[now]
                fr, fs = explicit_recent(maps['flip'], now, 3)
                b1, s1 = explicit_recent(maps['b1'], now, 5)
                b2, s2 = explicit_recent(maps['b2'], now, 5)
                b3, _ = explicit_recent(maps['b3'], now, 5)
                h2 = all_three(fr, current['red'], None if current['flip'] is None else not current['flip'])
                expected = dict(H1=current['flip'], H2=h2, H3=b1, H4=current['b2'], H5=b2,
                    b1_same=current['b1'], b3_same=current['b3'], b3_recent=b3)
                for key, value in expected.items():
                    assert nullable(row[key]) is value, (code, row['trade_date'], key, row[key], value)
                sources = dict(H1=now, H2=fs, H3=s1, H4=now, H5=s2)
                for h, i in sources.items():
                    actual = None if pd.isna(row[h+'_source_date']) else pd.Timestamp(row[h+'_source_date']).date()
                    expected_date = calendar[i] if expected[h] is True else None
                    assert actual == expected_date, (code, row['trade_date'], h, 'source date')
                checked_rows += 1
        if (number+1) % 10 == 0:
            print('independent resonance census', number+1, checked_rows, flush=True)
    assert checked_rows == len(saved)
    for file, frame in [('coverage.csv', saved), ('allowed_coverage.csv', saved.loc[saved.market_entry_allowed])]:
        table = pd.read_csv(output/file)
        for r in table.itertuples():
            values = frame[r.hypothesis].map(nullable)
            target = dict(true=True, false=False, unknown=None)[r.state]
            mask = values.map(lambda x: x is target)
            part = frame.loc[mask]
            assert (r.candidates, r.stocks, r.signal_days) == (len(part), part.ts_code.nunique(), part.trade_date.nunique())
    verify_ids(m['source_identities'])
    result = dict(status='passed', mother_rows=checked_rows, independent_b2_quote_rows=b2_rows,
        run_manifest_sha256=sha256_file(output/'manifest.json'), verifier_sha256=sha256_file(__file__),
        independent_arithmetic_sha256=sha256_file(THREE/'verify_b2_image_inputs.py'),
        elapsed_seconds=time.monotonic()-started,
        checks=['all input and artifact hashes', 'full-history brick formula recomputation',
            'second B2 KDJ/volume arithmetic on all needed stocks', 'explicit market-window membership',
            'all five labels/source dates and unknowns', 'unchanged old B3 identity', 'coverage conservation'])
    _write_json(OUTPUT/'CENSUS-VALIDATION.json', result)
    print(result, flush=True)


if __name__ == '__main__':
    run()
