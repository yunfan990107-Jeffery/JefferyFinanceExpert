"""Five pre-registered labels, full quote coverage, no new economic outcomes."""
from datetime import date
from pathlib import Path
import json
import time

import duckdb
import numpy as np
import pandas as pd

from core.strategy_resonance.inputs import OUTPUT, SNAPSHOT, freeze, verify_ids, read_json
from core.strategy_resonance.labels import HYPOTHESES, KEYS, stock_labels, join_candidates
from core.strategy_three.b2_image import RAW, image_observations, image_conditions
from core.strategy_two.inputs import _write_json, sha256_file

OLD_CUTOFF = date(2026, 7, 3)
PRICE = ['close', 'continuous_close', 'continuous_high', 'continuous_low']
QCOLUMNS = list(dict.fromkeys(RAW + ['white_line', 'yellow_line', 'j_value',
    'observed_history', 'research_eligible', 'is_entry_eligible', 'is_tradable', 'is_st_approx']))


def old_b3_states(quotes, occurrences):
    work = quotes[KEYS].copy()
    work['trade_date'] = pd.to_datetime(work.trade_date).dt.date
    old = occurrences.loc[occurrences['mode'].eq('b3') & occurrences.b3_hit, KEYS].copy()
    old['trade_date'] = pd.to_datetime(old.trade_date).dt.date
    hits = set(zip(old.ts_code, old.trade_date))
    work['b3'] = pd.Series([(c, d) in hits if d <= OLD_CUTOFF else pd.NA
                            for c, d in zip(work.ts_code, work.trade_date)], dtype='boolean')
    return work


def coverage(frame, fields=HYPOTHESES):
    rows = []
    for field in fields:
        col = frame[field].astype('boolean')
        for state, mask in [('true', col.fillna(False)), ('false', (~col).fillna(False)), ('unknown', col.isna())]:
            part = frame.loc[mask]
            rows.append(dict(hypothesis=field, state=state, candidates=len(part),
                stocks=part.ts_code.nunique(), signal_days=part.trade_date.nunique()))
    return pd.DataFrame(rows)


def run(output=OUTPUT/'census-v1'):
    output = Path(output)
    if output.exists():
        raise FileExistsError('new census output required')
    locked = freeze()
    output.mkdir()
    start = time.monotonic()
    manifest = dict(status='running', phase='label_free', new_economic_outcomes_computed=False,
        production_changed=False, historical_exploratory=True, **locked, parts=[],
        counts=dict(quote_rows=0, image_b2_through_old_cutoff=0, b1_through_old_cutoff=0))
    _write_json(output/'input-freeze.json', locked)
    _write_json(output/'manifest.json', manifest)
    wanted = pd.read_parquet(SNAPSHOT/'ranked.parquet')
    wanted['trade_date'] = pd.to_datetime(wanted.trade_date).dt.date
    prices = pd.read_parquet(SNAPSHOT/'bars.parquet', columns=KEYS+PRICE)
    prices['trade_date'] = pd.to_datetime(prices.trade_date).dt.date
    wanted_codes = set(wanted.ts_code)
    calendar = [date.fromisoformat(d) for d in locked['calendar']]
    slices = []
    try:
        for number, qp in enumerate(locked['quote_parts']):
            quotes = pd.read_parquet(qp, columns=QCOLUMNS)
            warm = pd.read_parquet(locked['warmup_parts'][number], columns=RAW)
            strict = pd.read_parquet(locked['signal_parts'][number], columns=KEYS+['strict12_proxy'])
            brick = pd.read_parquet(locked['brick_parts'][number], columns=KEYS+PRICE+['is_red', 'green_to_red'])
            old = pd.read_parquet(locked['old_b3_parts'][number])
            old_image = pd.read_parquet(locked['image_parts'][number], columns=KEYS)
            for f in (quotes, warm, strict, brick, old, old_image):
                f['trade_date'] = pd.to_datetime(f.trade_date).dt.date
            merged = quotes.merge(strict, on=KEYS, validate='one_to_one')
            assert len(merged) == len(quotes)
            merged = merged.merge(brick, on=KEYS, validate='one_to_one', suffixes=('', '_brick'))
            assert len(merged) == len(quotes)
            for field in PRICE:
                assert np.allclose(merged[field], merged[field+'_brick'], atol=1e-8, rtol=1e-10), field
            b3 = old_b3_states(quotes, old)
            merged['b3'] = b3.b3
            warm_map = dict(tuple(warm.groupby('ts_code', sort=False)))
            batch, image_keys = [], set()
            counts = manifest['counts']
            for code, stock in merged.groupby('ts_code', sort=True):
                stock = stock.reset_index(drop=True)
                obs = image_observations(stock[QCOLUMNS], history=warm_map.get(code))
                hit = image_conditions(obs).hit
                assert np.allclose(obs.j_value, stock.j_value, atol=1e-8, rtol=0, equal_nan=True), code
                old_hit = hit & stock.trade_date.le(OLD_CUTOFF)
                image_keys.update(zip(stock.loc[old_hit, 'ts_code'], stock.loc[old_hit, 'trade_date']))
                counts['quote_rows'] += len(stock)
                counts['image_b2_through_old_cutoff'] += int(old_hit.sum())
                counts['b1_through_old_cutoff'] += int((stock.strict12_proxy & stock.trade_date.le(OLD_CUTOFF)).sum())
                if code not in wanted_codes:
                    continue
                panel = stock[KEYS+PRICE].copy()
                panel['red'], panel['flip'] = stock.is_red.astype('boolean'), stock.green_to_red.astype('boolean')
                invalid = stock.observed_history.lt(114)
                panel.loc[invalid, ['red', 'flip']] = pd.NA
                panel['b1'], panel['b2'] = stock.strict12_proxy, hit
                labeled = stock_labels(panel, calendar)
                labeled['b1_same'] = stock.strict12_proxy.to_numpy()
                labeled['b3_same'] = stock.b3.to_numpy()
                b3panel = panel.copy()
                b3panel['b1'] = stock.b3
                labeled['b3_recent'] = stock_labels(b3panel, calendar).H3
                labels_wanted = labeled.merge(wanted.loc[wanted.ts_code.eq(code), KEYS], on=KEYS, validate='one_to_one')
                full_close = pd.concat([warm_map.get(code, stock.iloc[:0])[['continuous_close']],
                                        stock[['continuous_close']]], ignore_index=True).continuous_close
                offset = len(full_close)-len(stock)
                vol20 = full_close.pct_change(fill_method=None).rolling(20, min_periods=20).std().iloc[offset:].to_numpy()
                ma5 = full_close.rolling(5, min_periods=5).mean().iloc[offset:].to_numpy()
                ma20 = full_close.rolling(20, min_periods=20).mean().iloc[offset:].to_numpy()
                features = stock[KEYS].assign(vol20=vol20, ma_depth=ma5/ma20)
                labels_wanted = labels_wanted.merge(features, on=KEYS, validate='one_to_one')
                batch.append(labels_wanted)
            assert image_keys == set(zip(old_image.ts_code, old_image.trade_date)), ('old B2 signal parity', number)
            table = pd.concat(batch, ignore_index=True) if batch else pd.DataFrame(columns=KEYS)
            path = output/f'labels-{number:04d}.parquet'
            table.to_parquet(path, index=False)
            manifest['parts'].append(dict(path=path.name, rows=len(table), sha256=sha256_file(path)))
            slices.append(table)
            _write_json(output/'manifest.json', manifest)
            if (number+1) % 5 == 0:
                print(json.dumps(dict(phase='resonance_census', parts=number+1, **counts)), flush=True)
        assert manifest['counts'] == dict(quote_rows=7570683, image_b2_through_old_cutoff=6897,
                                         b1_through_old_cutoff=2797), manifest['counts']
        panel = pd.concat(slices, ignore_index=True)
        states = join_candidates(wanted, prices, panel)
        con = duckdb.connect()
        try:
            con.register('wanted', states[KEYS])
            con.read_parquet(locked['context_parts']).create_view('contexts')
            industry = con.execute('SELECT c.ts_code,c.trade_date,c.industry FROM contexts c JOIN wanted w USING(ts_code,trade_date)').df()
        finally:
            con.close()
        industry['trade_date'] = pd.to_datetime(industry.trade_date).dt.date
        states = states.merge(industry, on=KEYS, how='left', validate='one_to_one')
        states['market_entry_allowed'] = (states.entry_hit & states.cash_hit &
                                         (states.d17_market_day | states.strong_only_day))
        assert len(states) == 54075 and int(states.entry_hit.sum()) == 54032
        # Percentiles are made before reading outcomes, from the current allowed mother pool.
        for field, source in [('rank_pct', 'rank_score'), ('vol20_pct', 'vol20'), ('depth_pct', 'ma_depth')]:
            states[field] = np.nan
            subset = states.loc[states.market_entry_allowed]
            states.loc[subset.index, field] = subset.groupby('trade_date')[source].rank(pct=True)
        states.to_parquet(output/'signal_labels.parquet', index=False)
        fields = (*HYPOTHESES, 'b1_same', 'b3_same', 'b3_recent')
        coverage(states, fields).to_csv(output/'coverage.csv', index=False)
        coverage(states.loc[states.market_entry_allowed], fields).to_csv(output/'allowed_coverage.csv', index=False)
        annual = []
        for year, piece in states.loc[states.market_entry_allowed].groupby(pd.to_datetime(states.loc[states.market_entry_allowed].trade_date).dt.year):
            annual.append(coverage(piece, fields).assign(year=int(year)))
        pd.concat(annual, ignore_index=True).to_csv(output/'annual_coverage.csv', index=False)
        unknown = states.loc[states[list(HYPOTHESES)].isna().any(axis=1), KEYS+list(HYPOTHESES)]
        unknown.to_csv(output/'unknowns.csv', index=False)
        overlap = []
        for a in HYPOTHESES:
            for b in HYPOTHESES:
                mask = states.market_entry_allowed & states[a].fillna(False) & states[b].fillna(False)
                overlap.append(dict(first=a, second=b, candidates=int(mask.sum())))
        pd.DataFrame(overlap).to_csv(output/'overlap.csv', index=False)
        manifest['counts'].update(mother_rows=len(states), entry_hit=int(states.entry_hit.sum()),
            market_entry_allowed=int(states.market_entry_allowed.sum()), unknown_rows=len(unknown))
        verify_ids(locked['source_identities'])
        manifest.update(status='complete', elapsed_seconds=time.monotonic()-start,
            artifacts={p.name: sha256_file(p) for p in output.iterdir() if p.is_file() and p.name != 'manifest.json'})
        _write_json(output/'manifest.json', manifest)
        print(json.dumps(dict(status='complete', **manifest['counts'])), flush=True)
    except Exception as exc:
        manifest.update(status='failed', error=f'{type(exc).__name__}: {exc}')
        _write_json(output/'manifest.json', manifest)
        raise


if __name__ == '__main__':
    run()
