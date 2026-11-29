"""D54 raw double-five event census, with frozen causal industry strata."""
from datetime import date
from pathlib import Path
import time

import duckdb
import numpy as np
import pandas as pd

from core.quant.config import QuantSettings
from core.quant.data.repository import QuantRepository
from core.quant.data.universe import is_mainboard
from core.quant.engine.costs import CostModel
from core.quant.research import strategy_one_d33_rank as r
from core.quant.research.calendar_statistics import calendar_bootstrap, holm_adjust
from core.quant.research.double5_sector import (
    GROUPS, CONTRASTS, sector_states, nonoverlap_events, price_labels,
    daily_contrasts, describe_group, raw_double5_hits,
)
from core.quant.research.execution_budget_review import verify_archive
from core.quant.research.strategy_one_d50 import read_json

OUTPUT = Path('research/backtests/2026-10-19-d54-double5-sector')
SNAPSHOTS = Path('data/quant/research_cache/d54-double5-sector')
D52 = Path('research/backtests/2026-10-18-d52-sector-cycle')
D53 = Path('research/backtests/2026-10-18-d53-sector-prelaunch')
FROZEN = Path('research/backtests/2026-09-30-strategy-one-tail-repair/replay/manifest.json')
PERIODS = (('2016-2020', 2016, 2020), ('2021-2024', 2021, 2024), ('2025-2026', 2025, 2026))
START, END = pd.Timestamp('2016-01-04'), pd.Timestamp('2026-08-27')


def run():
    if (OUTPUT / 'manifest.json').exists():
        print('[D54] sealed', verify_archive(OUTPUT)); return
    if (OUTPUT / 'registry.json').exists() or SNAPSHOTS.exists():
        raise ValueError('preserve incomplete D54 run before restart')
    started = time.perf_counter()
    verify_archive(D52); verify_archive(D53)
    frozen = read_json(FROZEN)
    cache = Path(frozen['inputs']['candidate_cache'])
    if r._sha256(cache) != frozen['inputs']['candidate_cache_sha256']:
        raise ValueError('D54 raw cache drift')
    source_paths = [FROZEN, cache, D52 / 'manifest.json', D52 / 'daily_inputs.parquet',
        D52 / 'sector_features.parquet', D53 / 'manifest.json', D53 / 'future_labels.parquet',
        Path('config/quant/defaults.json'), Path('core/quant/factors/double_up_five.py'),
        Path('core/quant/data/repository.py'), Path('core/quant/data/universe.py'),
        Path('core/quant/data/adjustment.py'), Path('core/quant/research/calendar_statistics.py')]
    codes = [Path(__file__), Path(__file__).with_name('double5_sector.py')]
    registry = dict(spec_sha256=r._sha256(OUTPUT / 'SPEC.md'),
        source_hashes={str(p): r._sha256(p) for p in source_paths},
        code_hashes={str(p): r._sha256(p) for p in codes},
        period=[str(START.date()), str(END.date())], database_version='20260929',
        tests=45, formal='unchanged D23/v3', outcome='adjusted-price event proxy, not broker PnL')
    r._write_json(OUTPUT / 'registry.json', registry)
    SNAPSHOTS.mkdir(parents=True)
    repo = QuantRepository(QuantSettings.from_env().db_path, read_only=True)
    try:
        if repo.data_version() != '20260929':
            raise ValueError('D54 database version drift')
        master = repo.connection.execute('SELECT * FROM security_master ORDER BY ts_code').df()
        master.to_parquet(OUTPUT / 'security_master.parquet', index=False)
        main = master.loc[[is_mainboard(x.ts_code, x.market, x.exchange) for x in master.itertuples()]]
        codes = sorted(main.ts_code)
        calendar = pd.DatetimeIndex(repo.load_trade_dates(START.date(), END.date()))
        pd.DataFrame(dict(trade_date=calendar)).to_csv(OUTPUT / 'calendar.csv', index=False)
        members = repo.connection.execute('SELECT * FROM raw_industry_member ORDER BY ts_code,in_date').df()
        members.to_parquet(OUTPUT / 'industry_members.parquet', index=False)
        overlap = repo.connection.execute("""SELECT count(*) FROM raw_industry_member a JOIN raw_industry_member b
            ON a.ts_code=b.ts_code AND a.index_code<b.index_code
            AND a.in_date<coalesce(b.out_date,DATE '2099-01-01')
            AND b.in_date<coalesce(a.out_date,DATE '2099-01-01')""").fetchone()[0]
        if overlap:
            raise ValueError('D54 overlapping historical industries')
        con = duckdb.connect()
        try:
            raw = con.execute('SELECT ts_code,trade_date FROM read_parquet(?) WHERE raw_hit', [str(cache)]).df()
        finally:
            con.close()
        raw.trade_date = pd.to_datetime(raw.trade_date)
        raw = raw.loc[raw.ts_code.isin(codes)]
        frozen_hits = {code: set(g.trade_date) for code, g in raw.groupby('ts_code')}
        events, census, parity, snapshot_hashes = [], [], [], {}
        for batch, offset in enumerate(range(0, len(codes), 150)):
            bars = repo.load_standard_bars(date(2015, 1, 1), END.date(), codes[offset:offset+150])
            path = SNAPSHOTS / f'quotes-{batch:03d}.parquet'
            bars.to_parquet(path, index=False, compression='zstd')
            snapshot_hashes[str(path)] = r._sha256(path)
            for code, g in bars.groupby('ts_code', sort=True):
                g = g.sort_values('trade_date').reset_index(drop=True)
                g.trade_date = pd.to_datetime(g.trade_date)
                hits = raw_double5_hits(g)
                hits = hits & g.trade_date.between(START, END)
                actual = set(g.loc[hits, 'trade_date'])
                expected = frozen_hits.get(code, set())
                parity.append(dict(ts_code=code, calculated=len(actual), frozen=len(expected),
                    missing=len(expected-actual), extra=len(actual-expected)))
                if actual != expected:
                    pd.DataFrame(parity).to_csv(OUTPUT / 'raw_signal_parity.csv', index=False)
                    raise ValueError('raw double5 parity failed: ' + code)
                signal = g.loc[hits, ['ts_code', 'trade_date', 'is_entry_eligible']].copy()
                census.append(signal)
                chosen = nonoverlap_events(signal.loc[signal.is_entry_eligible.eq(True)], calendar)
                labels = price_labels(g, calendar)
                events.append(chosen.merge(labels, on='trade_date', validate='one_to_one'))
            print(f'[D54] {min(offset+150,len(codes))}/{len(codes)} symbols; '
                  f'{sum(len(x) for x in events):,} events; {time.perf_counter()-started:.0f}s', flush=True)
        if set(frozen_hits) - {x['ts_code'] for x in parity}:
            raise ValueError('raw signals lack quote history')
        pd.DataFrame(parity).to_csv(OUTPUT / 'raw_signal_parity.csv', index=False)
        signals = pd.concat(census, ignore_index=True)
        signals.to_parquet(OUTPUT / 'signal_census.parquet', index=False, compression='zstd')
        e = pd.concat(events, ignore_index=True)
        keys = e[['ts_code', 'trade_date']].assign(trade_date=lambda f: f.trade_date.dt.date)
        repo.connection.register('d54_keys', keys)
        mapping = repo.connection.execute("""SELECT k.ts_code,k.trade_date,i.index_code FROM d54_keys k
            LEFT JOIN raw_industry_member i ON k.ts_code=i.ts_code AND k.trade_date>=i.in_date
            AND (i.out_date IS NULL OR k.trade_date<i.out_date)""").df()
        repo.connection.unregister('d54_keys')
        mapping.trade_date = pd.to_datetime(mapping.trade_date)
        if len(mapping) != len(e) or mapping.duplicated(['ts_code', 'trade_date']).any():
            raise ValueError('D54 historical industry mapping')
        e = e.merge(mapping, on=['ts_code', 'trade_date'], validate='one_to_one')
        if repo.data_version() != registry['database_version']:
            raise ValueError('D54 database changed during read')
    finally:
        repo.close()
    r._write_json(OUTPUT / 'snapshot_hashes.json', snapshot_hashes)
    states = sector_states(pd.read_parquet(D52 / 'daily_inputs.parquet'),
                           pd.read_parquet(D52 / 'sector_features.parquet'))
    states.to_parquet(OUTPUT / 'sector_states.parquet', index=False)
    e = e.merge(states, on=['index_code', 'trade_date'], how='left', validate='many_to_one')
    e['group'] = e['group'].fillna('unknown')
    board = pd.read_parquet(D53 / 'future_labels.parquet',
        columns=['index_code', 'trade_date', 'return20', 'excess20']).rename(
            columns={'return20': 'sector_return', 'excess20': 'sector_market_excess'})
    e = e.merge(board, on=['index_code', 'trade_date'], how='left', validate='many_to_one')
    e['market_return'] = e.sector_return - e.sector_market_excess
    e['close_excess'] = e.close_net_return - e.sector_return
    e.to_parquet(OUTPUT / 'events.parquet', index=False, compression='zstd')
    summaries, yearly = [], []
    for sample in ('all_observations', 'no_endpoint_obstacle'):
        sample_events = e if sample == 'all_observations' else e.loc[~e.entry_obstacle & ~e.exit_obstacle]
        for period, lo, hi in (('all', 2016, 2026), *PERIODS):
            part = sample_events.loc[sample_events.trade_date.dt.year.between(lo, hi)]
            groups = [('all', part), ('known', part.loc[part.group.ne('unknown')]),
                ('all_up', part.loc[part.group.isin(GROUPS[:3])])]
            groups += [(group, part.loc[part.group.eq(group)]) for group in GROUPS]
            for group, data in groups:
                summaries.append(dict(sample=sample, period=period, group=group, **describe_group(data)))
    pd.DataFrame(summaries).to_csv(OUTPUT / 'summary.csv', index=False)
    for (year, group), data in e.groupby([e.trade_date.dt.year, 'group']):
        yearly.append(dict(year=int(year), group=group, **describe_group(data)))
    pd.DataFrame(yearly).to_csv(OUTPUT / 'yearly.csv', index=False)
    industry = [dict(index_code=code, group=group, **describe_group(data))
        for (code, group), data in e.groupby(['index_code', 'group'])]
    pd.DataFrame(industry).to_csv(OUTPUT / 'industries.csv', index=False)
    contrasts = daily_contrasts(e)
    contrasts.to_parquet(OUTPUT / 'daily_contrasts.parquet', index=False)
    intervals = []
    for contrast in CONTRASTS:
        trace = contrasts.loc[contrasts.contrast.eq(contrast)].set_index('trade_date')
        for metric in ('mean', 'win', 'excess'):
            for period, lo, hi in PERIODS:
                dates = calendar[(calendar.year >= lo) & (calendar.year <= hi)]
                intervals.append(dict(contrast=contrast, metric=metric, period=period,
                    **calendar_bootstrap(trace[metric], dates, block_length=60, samples=1000, seed=7)))
    table = pd.DataFrame(intervals)
    table['holm_p'] = holm_adjust(table.p_centered)
    table.to_csv(OUTPUT / 'intervals.csv', index=False)
    cases = []
    for group, data in e.loc[e.net_return.notna()].groupby('group'):
        cases.extend([data.nlargest(3, 'net_return').assign(case='high_return'),
                      data.nsmallest(3, 'net_return').assign(case='low_return')])
    pd.concat(cases, ignore_index=True).to_csv(OUTPUT / 'cases.csv', index=False)
    audit = dict(status='research_complete_awaiting_review', elapsed_seconds=time.perf_counter()-started,
        master_mainboard=len(codes), raw_signals=len(signals), eligible_signals=int(signals.is_entry_eligible.sum()),
        events=len(e), matured=int(e.net_return.notna().sum()), unmapped=int(e.index_code.isna().sum()),
        unknown_group=int(e.group.eq('unknown').sum()), raw_signal_mismatches=0, historical_overlap=overlap,
        costs=CostModel.load_defaults().to_dict(), formal_strategy='unchanged D23/v3',
        production_upgrade=False, outcome='standardized adjusted-price proxy, not executable account')
    r._write_json(OUTPUT / 'run_status.json', audit)
    print('[D54] finished', audit, flush=True)


if __name__ == '__main__':
    run()
