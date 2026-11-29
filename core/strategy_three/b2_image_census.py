"""Freeze image-defined B2 opportunities before computing new economic labels."""
import argparse
from collections import Counter
from datetime import date
import json
from pathlib import Path
import time

import numpy as np
import pandas as pd

from core.strategy_three.b2_image import RAW, CONDITIONS, image_observations, image_conditions
from core.strategy_three.calendar_study import checked_parts
from core.strategy_three.strict12_baseline import verify_baseline
from core.strategy_three.study import OUTPUT
from core.strategy_two.inputs import ROOT, sha256_file, _write_json

QCOLS = list(dict.fromkeys(RAW + ['white_line', 'yellow_line', 'j_value', 'is_entry_eligible',
    'is_tradable', 'research_eligible', 'is_st_approx']))
CUTOFF = date(2026, 7, 3)


def run(output):
    output = Path(output).resolve()
    if output.exists():
        raise FileExistsError('fresh image B2 census output required')
    base = verify_baseline()
    parent_root = ROOT / base['reference_run']
    pm = json.loads((parent_root / 'manifest.json').read_text(encoding='utf-8'))
    ids = dict(pm['source_identities'])
    for p, h in ids.items():
        assert sha256_file(p) == h, p
    _, warmups = checked_parts(parent_root, 'warmup_parts', ids)
    _, quotes = checked_parts(ROOT / 'data/strategy_three/2026-10-25-b1-v1', 'parts', ids)
    for p in (Path(__file__), Path(__file__).with_name('b2_image.py'), ROOT / 'core/quant/factors/common.py',
              OUTPUT / 'B2-IMAGE-SPEC.md', OUTPUT / 'B2-IMAGE-PROTOCOL.md',
              OUTPUT / 'sources/b2-image-v1/rules.jpg', OUTPUT / 'sources/b2-image-v1/basics.jpg'):
        ids[str(p)] = sha256_file(p)
    assert len(quotes) == len(warmups) == 55
    output.mkdir(parents=True)
    start = time.monotonic()
    m = dict(status='running', phase='frozen_inputs', strategy_id='b2.image.v1', new_economic_outcomes_computed=False,
        old_baselines_changed=False, production_changed=False, historical_exploratory=True, goal_complete=False,
        source_identities=ids, calendar=pm['calendar'], quote_parts=quotes, warmup_parts=warmups,
        exit_parts=pm['exit_parts'], occurrence_parts=[], counts={}, funnel={})
    _write_json(output / 'input-freeze.json', dict(source_identities=ids, quotes=quotes, warmups=warmups,
        outcomes_read=False, thresholds_frozen=True))
    m['input_freeze_sha256'] = sha256_file(output / 'input-freeze.json')
    _write_json(output / 'manifest.json', m)
    totals, funnel, single = Counter(), Counter(), Counter()
    try:
        for number, qp in enumerate(quotes):
            frame = pd.read_parquet(qp, columns=QCOLS)
            history = pd.read_parquet(warmups[number], columns=RAW)
            for f in (frame, history):
                f['trade_date'] = pd.to_datetime(f.trade_date).dt.date
            warm = dict(tuple(history.groupby('ts_code', sort=False)))
            rows = []
            for code, stock in frame.groupby('ts_code', sort=True):
                stock = stock.reset_index(drop=True)
                obs = image_observations(stock, history=warm.get(code))
                assert np.allclose(obs.j_value, stock.j_value, rtol=0, atol=1e-8, equal_nan=True), (code, 'cached J differs')
                flags = image_conditions(obs)
                inside = obs.trade_date.le(CUTOFF)
                cumulative = inside.copy()
                for condition in CONDITIONS:
                    single[condition] += int((inside & flags[condition]).sum())
                    cumulative &= flags[condition]
                    funnel[condition] += int(cumulative.sum())
                hit = flags.hit & inside
                rows.append(pd.concat([obs.loc[hit], flags.loc[hit]], axis=1))
                totals['quote_rows'] += len(stock)
                totals['stocks'] += 1
                totals['signals'] += int(hit.sum())
            table = pd.concat(rows, ignore_index=True)
            path = output / f'occurrences-{number:04d}.parquet'
            table.to_parquet(path, index=False)
            m['occurrence_parts'].append(dict(path=path.name, rows=len(table), sha256=sha256_file(path)))
            m.update(counts=dict(totals), funnel=dict(funnel), individual_conditions=dict(single))
            _write_json(output / 'manifest.json', m)
            if (number + 1) % 10 == 0:
                print(json.dumps(dict(phase='image_b2_census', parts=number + 1, counts=dict(totals))), flush=True)
        assert totals['quote_rows'] == 7570683
        events = pd.concat([pd.read_parquet(output / p['path']) for p in m['occurrence_parts']], ignore_index=True)
        assert not events.duplicated(['ts_code', 'trade_date']).any()
        year = pd.to_datetime(events.trade_date).dt.year
        annual = [dict(year=y, signals=int(year.eq(y).sum()), stocks=int(events.loc[year.eq(y), 'ts_code'].nunique()),
            signal_days=int(events.loc[year.eq(y), 'trade_date'].nunique())) for y in range(2016, 2027)]
        pd.DataFrame(annual).to_csv(output / 'annual-coverage.csv', index=False)
        _write_json(output / 'coverage.json', dict(**dict(totals), signal_stocks=int(events.ts_code.nunique()),
            signal_days=int(events.trade_date.nunique()), new_economic_outcomes_computed=False))
        for p, h in ids.items():
            assert sha256_file(p) == h, p
        verify_baseline()
        m.update(status='complete', phase='label_free_complete', elapsed_seconds=time.monotonic() - start,
            artifacts={p.name: sha256_file(p) for p in output.iterdir() if p.is_file() and p.name != 'manifest.json'})
        _write_json(output / 'manifest.json', m)
        print((output / 'coverage.json').read_text(encoding='utf-8'), flush=True)
    except Exception as exc:
        m.update(status='failed', error=f'{type(exc).__name__}: {exc}')
        _write_json(output / 'manifest.json', m)
        raise


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--output', type=Path, default=OUTPUT / 'b2-image-inputs-v1')
    run(parser.parse_args().output)
