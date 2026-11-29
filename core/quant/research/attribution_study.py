"""D0/D1: reproducible calendar labels and four-arm attribution (not a portfolio).

Run with --db, --output and --cache-dir. The database is read-only. Batches are
content-versioned Parquet; interrupted runs resume completed batches.
"""
from __future__ import annotations

import argparse
from datetime import date, timedelta
import hashlib
import inspect
import json
from pathlib import Path
import time

import duckdb
import numpy as np
import pandas as pd

from core.quant.data.repository import QuantRepository
from core.quant.engine.costs import CostModel
from core.quant.factors.base import resolve_params
from core.quant.factors.double_up_five import DOUBLE_UP_FIVE_V1
from core.quant.research.calendar_labels import LABEL_VERSION, build_calendar_labels
from core.quant.research.calendar_statistics import calendar_bootstrap, holm_adjust

STUDY_VERSION = 'attribution.calendar.v1'
PERIODS = {'discovery': ('2016-01-01', '2021-01-01'),
           'validation': ('2021-01-01', '2024-01-01'),
           'retrospective_test': ('2024-01-01', None)}


def nonoverlapping(events: pd.DataFrame, candidates: pd.Series) -> np.ndarray:
    """Rejected orders do not open a position; held names cannot be repurchased."""
    selected = np.zeros(len(events), dtype=bool)
    blocked_until = pd.Timestamp.min
    for i in np.flatnonzero(candidates.fillna(False).to_numpy(dtype=bool)):
        row = events.iloc[i]
        if row.signal_date < blocked_until:
            continue
        selected[i] = True
        if row.entered:
            blocked_until = row.exit_date if pd.notna(row.exit_date) else pd.Timestamp.max
    return selected


def industry_at_dates(dates: pd.Series, intervals: pd.DataFrame) -> np.ndarray:
    result = np.full(len(dates), '', dtype=object)
    for row in intervals.itertuples():
        mask = dates.ge(row.in_date) & (dates.lt(row.out_date) if pd.notna(row.out_date) else True)
        if np.any(mask & (result != '')):
            raise ValueError('overlapping historical industry intervals')
        result[mask] = row.index_code
    return result


def reporting_periods(events: pd.DataFrame, calendar: pd.DatetimeIndex, horizon: int) -> pd.Series:
    """A common date embargo plus actual-exit purging; failures remain auditable."""
    result = pd.Series('purged', index=events.index)
    for name, (start, end) in PERIODS.items():
        mask = events.signal_date.ge(start)
        if end:
            before = calendar[calendar < end]
            cutoff = before[-horizon] if len(before) >= horizon else pd.Timestamp(start)
            mask &= events.signal_date.lt(cutoff)
            mask &= events.exit_date.isna() | events.exit_date.lt(end)
        result.loc[mask] = name
    # Entire calendar tail is removed equally, not according to observed returns.
    if len(calendar) <= horizon:
        result[:] = 'purged'
    else:
        result.loc[events.signal_date > calendar[-horizon-1]] = 'purged'
    return result


def matching_pairs(day: pd.DataFrame, signal: str, seed: int) -> tuple[np.ndarray, np.ndarray]:
    """Exact same-date industry/volatility/liquidity terciles; no outcome filter."""
    ready = day.industry.ne('') & day.volatility.notna() & day.liquidity.notna()
    work = day.loc[ready].copy()
    if work.empty:
        return np.array([], dtype=int), np.array([], dtype=int)
    keys = ['industry']
    for name in ('volatility', 'liquidity'):
        # Average ties preserve identical values in the same contemporaneous bin.
        key = name + '_bin'
        work[key] = np.minimum((work[name].rank(pct=True) * 3).astype(int), 2)
        keys.append(key)
    rng = np.random.default_rng(seed)
    signal_indices, control_indices = [], []
    for _, group in work.groupby(keys, sort=True):
        targets = group.index[group[signal]].to_numpy()
        controls = group.index[~group.raw_hit].to_numpy()
        if not len(targets) or not len(controls):
            continue
        signal_indices.extend(targets)
        control_indices.extend(rng.choice(controls, size=len(targets), replace=True))
    return np.asarray(signal_indices, dtype=int), np.asarray(control_indices, dtype=int)


def _signature(db: Path, args) -> str:
    digest = hashlib.sha256()
    digest.update(json.dumps(dict(version=STUDY_VERSION, start=args.start, end=args.end,
                                 horizon=args.horizon, batch_size=args.batch_size,
                                 size=db.stat().st_size, mtime=db.stat().st_mtime_ns,
                                 costs=CostModel.load_defaults().to_dict()), sort_keys=True).encode())
    # Include all implementation dependencies, not just the orchestration file.
    root = Path(__file__).resolve().parents[1]
    for path in sorted(root.rglob('*.py')):
        digest.update(str(path.relative_to(root)).encode())
        digest.update(path.read_bytes())
    return digest.hexdigest()


def label_code_signature() -> str:
    """Separate expensive label dependencies from changeable report statistics."""
    digest = hashlib.sha256(STUDY_VERSION.encode())
    root = Path(__file__).resolve().parents[1]
    paths = sorted(list((root/'data').rglob('*.py')) + list((root/'factors').rglob('*.py'))
                   + [root/'engine/costs.py', root/'research/calendar_labels.py'])
    for path in paths:
        digest.update(str(path.relative_to(root)).encode())
        digest.update(path.read_bytes())
    for function in (nonoverlapping, industry_at_dates, reporting_periods, create_cache):
        digest.update(inspect.getsource(function).encode())
    return digest.hexdigest()


def create_cache(repo, args, calendar, market, cache):
    codes = repo.mainboard_security_codes()
    master = repo.connection.execute('SELECT ts_code, delist_date FROM security_master').df().set_index('ts_code')
    memberships = repo.connection.execute('SELECT ts_code, index_code, in_date, out_date FROM raw_industry_member').df()
    by_member = {code: group for code, group in memberships.groupby('ts_code')}
    params = resolve_params(DOUBLE_UP_FIVE_V1, {})
    start = date.fromisoformat(args.start)
    end = date.fromisoformat(args.end)
    started = time.monotonic()
    paths = []
    for offset in range(0, len(codes), args.batch_size):
        path = cache / f'batch-{offset:05d}.parquet'
        paths.append(path)
        if path.exists():
            continue
        bars = repo.load_standard_bars(start - timedelta(days=100), end, codes[offset:offset+args.batch_size])
        frames = []
        for code, stock in bars.groupby('ts_code', sort=True):
            stock = stock.sort_values('trade_date').reset_index(drop=True)
            stock['trade_date'] = pd.to_datetime(stock.trade_date)
            features = DOUBLE_UP_FIVE_V1.compute(stock, params)
            stock['raw_hit'] = features.hit.fillna(False).astype(bool)
            stock['volatility'] = stock.continuous_close.pct_change(fill_method=None).rolling(20).std()
            stock['liquidity'] = stock.amount_yuan.rolling(20).mean()
            events = build_calendar_labels(stock, calendar, horizon=args.horizon,
                                           delist_date=master.loc[code, 'delist_date'])
            if events.empty:
                continue
            extra = stock[['trade_date', 'raw_hit', 'volatility', 'liquidity']].rename(columns={'trade_date': 'signal_date'})
            events = events.merge(extra, on='signal_date', validate='one_to_one')
            events['industry'] = industry_at_dates(events.signal_date, by_member.get(code, memberships.iloc[:0]))
            events['strong'] = events.signal_date.map(market.strong).fillna(False).astype(bool)
            events['B'] = nonoverlapping(events, events.raw_hit)
            events['D'] = nonoverlapping(events, events.raw_hit & events.strong)
            events['period'] = reporting_periods(events, calendar, args.horizon)
            frames.append(events)
        if frames:
            chunk = pd.concat(frames, ignore_index=True)
            temporary = path.with_suffix('.partial.parquet')
            chunk.to_parquet(temporary, index=False, compression='zstd')
            temporary.replace(path)
            print(json.dumps(dict(stage='labels', codes_done=min(offset+args.batch_size, len(codes)),
                                  codes_total=len(codes), rows=len(chunk), elapsed_s=round(time.monotonic()-started))), flush=True)
    return [str(p) for p in paths if p.exists()]


def _outcomes(day):
    # Cancelled slots hold cash (0); unresolved held positions retain a -100% stress bound.
    entered = day.entered.to_numpy(dtype=bool)
    closed = day.status.eq('closed').to_numpy()
    returns = day.net_return_pct.to_numpy(dtype=float)
    day['complete'] = np.where(closed, returns, np.nan)
    day['stress'] = np.where(closed, returns, np.where(entered, -100., 0.))
    return day


def aggregate(paths, args, market, output):
    connection = duckdb.connect()
    connection.read_parquet(paths).create_view('events')
    audit = connection.sql("SELECT year(signal_date) AS report_year, status, period, count(*) A, sum(CAST(B AS INTEGER)) B, sum(CAST(strong AS INTEGER)) C, sum(CAST(D AS INTEGER)) D FROM events GROUP BY ALL ORDER BY ALL").df()
    audit.to_csv(output / 'status_audit.csv', index=False)
    daily, matched, examples = [], [], []
    for year in range(int(args.start[:4]), int(args.end[:4])+1):
        frame = connection.execute("SELECT * FROM events WHERE year(signal_date)=? AND period <> 'purged' ORDER BY signal_date, ts_code", [year]).df()
        for timestamp, day in frame.groupby('signal_date', sort=True):
            if timestamp not in market.index or pd.isna(market.loc[timestamp, 'market_daily_return_ew']):
                raise ValueError(f'missing market context: {timestamp}')
            day = _outcomes(day.reset_index(drop=True))
            strong = bool(day.strong.iloc[0])
            for arm, mask in (('A', np.ones(len(day), dtype=bool)), ('B', day.B),
                              ('C', np.full(len(day), strong)), ('D', day.D)):
                group = day.loc[mask]
                if group.empty:
                    continue
                returns = group.complete.dropna()
                daily.append(dict(signal_date=timestamp, period=day.period.iloc[0], arm=arm,
                                  attempts=len(group), entered=int(group.entered.sum()), closed=len(returns),
                                  mean_net=returns.mean(), median_net=returns.median(),
                                  wins=int(returns.gt(0).sum()), win_sum=returns.clip(lower=0).sum(),
                                  loss_sum=-returns.clip(upper=0).sum(), stress_mean=group.stress.mean(),
                                  no_adjustment_mean=group.loc[~group.adjustment_changed, 'complete'].mean(),
                                  strong=strong))
            for arm in ('B', 'D'):
                total = int(day[arm].sum())
                if not total:
                    continue
                for seed in range(args.seed, args.seed+5):
                    left, right = matching_pairs(day, arm, seed + int(timestamp.strftime('%Y%m%d')))
                    if len(left):
                        a, b = day.loc[left], day.loc[right]
                        pair_valid = a.complete.notna().to_numpy() & b.complete.notna().to_numpy()
                        difference = a.complete.to_numpy() - b.complete.to_numpy()
                        value = np.mean(difference[pair_valid]) if pair_valid.any() else np.nan
                        stress = np.mean(a.stress.to_numpy() - b.stress.to_numpy())
                        if seed == args.seed and len(examples) < 300:
                            for i in np.flatnonzero(pair_valid)[:2]:
                                examples.append(dict(date=timestamp, arm=arm, signal=a.ts_code.iloc[i],
                                                     control=b.ts_code.iloc[i], industry=a.industry.iloc[i],
                                                     signal_return=a.complete.iloc[i], control_return=b.complete.iloc[i],
                                                     difference=difference[i]))
                    else:
                        pair_valid, value, stress = np.array([], dtype=bool), np.nan, np.nan
                    matched.append(dict(signal_date=timestamp, period=day.period.iloc[0], arm=arm,
                                        seed=seed, candidates=total, matched=len(left),
                                        valid_pairs=int(pair_valid.sum()), distinct_controls=len(np.unique(right)),
                                        mean_difference=value, stress_difference=stress, strong=strong))
        print(json.dumps(dict(stage='aggregate', year=year, rows=len(frame))), flush=True)
    connection.close()
    daily = pd.DataFrame(daily)
    matches = pd.DataFrame(matched)
    daily.to_csv(output / 'daily.csv', index=False)
    matches.to_csv(output / 'matched_daily.csv', index=False)
    pd.DataFrame(examples).to_csv(output / 'pair_examples.csv', index=False)
    return daily, matches


def summarize(daily, matched, calendar, args, output):
    summaries, comparisons = [], []
    # Seed repeats are averaged per date, never counted as independent observations.
    repeats = matched.groupby(['signal_date', 'period', 'arm'], as_index=False).agg(
        mean_difference=('mean_difference', 'mean'), stress_difference=('stress_difference', 'mean'),
        coverage=('matched', 'mean'), candidates=('candidates', 'first'))
    for period, (start, end) in PERIODS.items():
        subset = daily[daily.period.eq(period)]
        dates = calendar[(calendar >= start) & (calendar < end if end else True)]
        if dates.empty:
            continue
        for arm, group in subset.groupby('arm'):
            closed = group.closed.sum()
            summaries.append(dict(period=period, arm=arm, dates=len(group), attempts=int(group.attempts.sum()),
                                  entered=int(group.entered.sum()), closed=int(closed),
                                  event_mean_net=float((group.mean_net.fillna(0)*group.closed).sum()/closed) if closed else np.nan,
                                  date_mean_net=group.mean_net.mean(), win_rate=group.wins.sum()/closed if closed else np.nan,
                                  profit_factor=group.win_sum.sum()/group.loss_sum.sum() if group.loss_sum.sum() else np.nan,
                                  event_stress_mean=(group.stress_mean*group.attempts).sum()/group.attempts.sum(),
                                  date_stress_mean=group.stress_mean.mean(),
                                  date_no_adjustment_mean=group.no_adjustment_mean.mean()))
        for outcome in ('mean_net', 'stress_mean'):
            pivot = subset.pivot(index='signal_date', columns='arm', values=outcome).reindex(columns=list('ABCD'))
            for name, left, right in (('B_minus_A', 'B', 'A'), ('D_minus_C', 'D', 'C')):
                for block in (20, 40):
                    result = calendar_bootstrap(pivot[left]-pivot[right], dates, samples=args.bootstrap_samples,
                                                seed=args.seed, block_length=block)
                    comparisons.append(dict(period=period, comparison=name, outcome=outcome, **result))
        for arm in ('B', 'D'):
            group = repeats[repeats.period.eq(period) & repeats.arm.eq(arm)].set_index('signal_date')
            for outcome in ('mean_difference', 'stress_difference'):
                for block in (20, 40):
                    result = calendar_bootstrap(group[outcome], dates, samples=args.bootstrap_samples,
                                                seed=args.seed, block_length=block)
                    comparisons.append(dict(period=period, comparison=arm+'_minus_matched', outcome=outcome, **result))
    pd.DataFrame(summaries).to_csv(output / 'summary.csv', index=False)
    comparisons = pd.DataFrame(comparisons)
    # All 12 historical main comparisons are a single declared family. Sensitivities not extra discoveries.
    primary = comparisons.block_length.eq(20) & comparisons.outcome.isin(['mean_net', 'mean_difference'])
    comparisons.loc[primary, 'p_holm'] = holm_adjust(comparisons.loc[primary, 'p_centered'])
    comparisons.to_csv(output / 'comparisons.csv', index=False)
    coverage = matched.groupby(['period', 'arm', 'seed']).agg(candidates=('candidates', 'sum'),
                                                           matched=('matched', 'sum'), valid_pairs=('valid_pairs', 'sum'))
    coverage['coverage'] = coverage.matched / coverage.candidates
    coverage.to_csv(output / 'matching_coverage.csv')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--db', required=True)
    parser.add_argument('--output', required=True)
    parser.add_argument('--cache-dir', required=True)
    parser.add_argument('--start', default='2016-01-01')
    parser.add_argument('--end', default='2026-08-27')
    parser.add_argument('--horizon', type=int, default=20)
    parser.add_argument('--batch-size', type=int, default=100)
    parser.add_argument('--bootstrap-samples', type=int, default=1000)
    parser.add_argument('--seed', type=int, default=7)
    args = parser.parse_args()
    if args.horizon < 2 or args.batch_size < 1:
        parser.error('executable research requires horizon >= 2 and batch-size >= 1')
    db, output = Path(args.db), Path(args.output)
    output.mkdir(parents=True, exist_ok=True)
    signature = _signature(db, args)
    cache = Path(args.cache_dir) / signature[:20]
    cache.mkdir(parents=True, exist_ok=True)
    repo = QuantRepository(db, read_only=True)
    try:
        start, end = date.fromisoformat(args.start), date.fromisoformat(args.end)
        calendar = pd.DatetimeIndex(repo.load_trade_dates(start, end))
        market = repo.load_market_states(start, end, 'market.v1')
        market['trade_date'] = pd.to_datetime(market.trade_date)
        if market.trade_date.duplicated().any():
            raise ValueError('market states must contain one value per exchange date')
        market = market.set_index('trade_date').sort_index()
        training = market.loc[market.index < '2021-01-01', 'market_daily_return_ew'].dropna()
        if len(training) < 200:
            raise ValueError('insufficient discovery dates to freeze threshold')
        threshold = float(training.quantile(.8))
        market['strong'] = market.market_daily_return_ew.ge(threshold)
        manifest = dict(version=STUDY_VERSION, label_version=LABEL_VERSION, signature=signature,
                        label_code_signature=label_code_signature(),
                        arguments=vars(args), cache=str(cache.resolve()), costs=CostModel.load_defaults().to_dict(),
                        market_strong_threshold=threshold, threshold_training_dates=len(training),
                        market_data_signatures=sorted(market.data_signature.unique()),
                        status='running', return_basis='adjusted-price reinvested-exposure proxy, not a cash ledger',
                        hypothesis_status='retrospective; all historical periods have been examined',
                        main_comparisons='B-A, D-C, B-matched, D-matched; Holm across 3 periods',
                        matching='same-date industry and contemporaneous vol20/amount20 terciles; 5 seeds; replacement',
                        execution='next-open; cancel unavailable entries; exchange-calendar H20 close; delay blocked exits',
                        overlap='A/C overlapping daily baskets; B/D independently no overlapping positions per name',
                        fees='commission25bp/10=2.5bp each side, min5; stamp10bp before20230828 then5bp; transfer0.2bp before20220429 then0.1bp; slippage10bp each side')
        (output / 'manifest.json').write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding='utf-8')
        paths = create_cache(repo, args, calendar, market, cache)
        manifest.update(status='labels_complete', cache_batches=len(paths))
        (output / 'manifest.json').write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding='utf-8')
    finally:
        repo.close()
    daily, matched = aggregate(paths, args, market, output)
    summarize(daily, matched, calendar, args, output)
    manifest.update(status='complete', cache_batches=len(paths), daily_rows=len(daily))
    (output / 'manifest.json').write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps(dict(stage='complete', output=str(output.resolve())), ensure_ascii=False), flush=True)


if __name__ == '__main__':
    main()
