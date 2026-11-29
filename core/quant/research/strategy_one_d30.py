"""Frozen D30 correlation diagnosis and declining selling-pressure experiment."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path

import numpy as np
import pandas as pd

from core.quant.config import QuantSettings
from core.quant.data.repository import QuantRepository
from core.quant.research.calendar_statistics import calendar_bootstrap
from core.quant.research.cash_breadth_reversal_backtest import _json_safe
from core.quant.research.signal_quality_study import matched_high_deltas


ROOT = Path('research/backtests')
BASE = ROOT / '2026-09-22-d23-recent-cohort-risk/candidates/recent_cohort_any_loss_cap5'
CENSUS = ROOT / '2026-09-28-strategy-one-selection-attribution/unlimited/attributed_trades.csv'
OUTPUT = ROOT / '2026-10-04-d30-risk-pressure'


def correlation_snapshot(returns: pd.DataFrame, when, codes: list[str]) -> pd.DataFrame:
    """Pairwise correlations on 60 calendar sessions, minimum 40 shared returns."""
    codes = sorted(set(codes))
    sample = returns.loc[:pd.Timestamp(when)].tail(60).reindex(columns=codes)
    correlations = sample.corr(min_periods=40)
    correlations = correlations.mask(np.eye(len(codes), dtype=bool))
    return pd.DataFrame({
        'max_corr': correlations.max(axis=1),
        'mean_corr': correlations.mean(axis=1),
        'peer_count': correlations.count(axis=1),
        'expected_peers': max(len(codes) - 1, 0),
        'volatility60': sample.std(ddof=1).where(sample.count().ge(40)) * np.sqrt(252),
    })


def drawdown_episodes(equity: pd.DataFrame) -> pd.DataFrame:
    """Non-overlapping peak-to-recovery episodes, with an explicit open tail."""
    work = equity.sort_values('trade_date').reset_index(drop=True)
    peak = trough = 0
    rows = []
    for i in range(1, len(work)):
        if work.equity.iloc[i] >= work.equity.iloc[peak]:
            if trough != peak:
                rows.append({'peak_date': work.trade_date.iloc[peak],
                             'trough_date': work.trade_date.iloc[trough],
                             'recovery_date': work.trade_date.iloc[i],
                             'max_drawdown': 1 - work.equity.iloc[trough] / work.equity.iloc[peak]})
            peak = trough = i
        elif work.equity.iloc[i] < work.equity.iloc[trough]:
            trough = i
    if trough != peak:
        rows.append({'peak_date': work.trade_date.iloc[peak],
                     'trough_date': work.trade_date.iloc[trough],
                     'recovery_date': pd.NaT,
                     'max_drawdown': 1 - work.equity.iloc[trough] / work.equity.iloc[peak]})
    return pd.DataFrame(rows).sort_values('max_drawdown', ascending=False).reset_index(drop=True)


def load_pressure_features(connection, keys: pd.DataFrame) -> pd.DataFrame:
    """20 prior observed sessions; no signal candle in pressure or prior return."""
    connection.register('d30_keys', keys[['ts_code', 'signal_date']].drop_duplicates())
    try:
        return connection.execute('''
        WITH prices AS (
          SELECT d.*, d.close * a.adj_factor AS adj_close
          FROM raw_daily d JOIN raw_adj_factor a USING(ts_code, trade_date)
          WHERE d.ts_code IN (SELECT DISTINCT ts_code FROM d30_keys)
            AND d.trade_date BETWEEN
              (SELECT min(signal_date) - INTERVAL 120 DAY FROM d30_keys)
              AND (SELECT max(signal_date) FROM d30_keys)
        ), daily AS (
          SELECT *, adj_close / lag(adj_close) OVER w - 1 AS ret,
                 vol / nullif(avg(vol) OVER w5, 0) AS rv,
                 count(vol) OVER w5 AS vol_history
          FROM prices WINDOW w AS (PARTITION BY ts_code ORDER BY trade_date),
          w5 AS (PARTITION BY ts_code ORDER BY trade_date ROWS BETWEEN 5 PRECEDING AND 1 PRECEDING)
        ), features AS (
          SELECT ts_code, trade_date,
            avg(CASE WHEN ret < 0 AND vol_history = 5 THEN rv END) OVER recent AS recent_pressure,
            avg(CASE WHEN ret < 0 AND vol_history = 5 THEN rv END) OVER older AS old_pressure,
            count(CASE WHEN ret < 0 AND vol_history = 5 THEN rv END) OVER recent AS recent_down_days,
            count(CASE WHEN ret < 0 AND vol_history = 5 THEN rv END) OVER older AS old_down_days,
            lag(adj_close, 1) OVER w / nullif(lag(adj_close, 11) OVER w, 0) - 1 AS prior_return10,
            avg(amount) OVER recent AS liquidity
          FROM daily WINDOW w AS (PARTITION BY ts_code ORDER BY trade_date),
          recent AS (PARTITION BY ts_code ORDER BY trade_date ROWS BETWEEN 10 PRECEDING AND 1 PRECEDING),
          older AS (PARTITION BY ts_code ORDER BY trade_date ROWS BETWEEN 20 PRECEDING AND 11 PRECEDING)
        )
        SELECT k.*, f.recent_pressure / nullif(f.old_pressure, 0) AS pressure_ratio,
               f.recent_down_days, f.old_down_days, f.prior_return10, f.liquidity, b.total_mv
        FROM d30_keys k LEFT JOIN features f ON k.ts_code=f.ts_code AND k.signal_date=f.trade_date
        LEFT JOIN raw_daily_basic b ON k.ts_code=b.ts_code AND k.signal_date=b.trade_date
        ''').df()
    finally:
        connection.unregister('d30_keys')


def _period(dates: pd.Series) -> np.ndarray:
    return np.select([dates.dt.year.le(2020), dates.dt.year.le(2024)],
                     ['2016-2020', '2021-2024'], default='2025-2026')


def _group_summary(frame: pd.DataFrame, grouping: list[str]) -> pd.DataFrame:
    return frame.groupby(grouping, dropna=False, observed=True).agg(
        trades=('return_pct', 'size'), dates=('signal_date', 'nunique'),
        mean_return_pct=('return_pct', 'mean'),
        median_return_pct=('return_pct', 'median'),
        stop_rate=('is_stop', 'mean'), win_rate=('is_win', 'mean'),
    ).reset_index()


def risk_diagnosis(repository, trades: pd.DataFrame, equity: pd.DataFrame):
    conn = repository.connection
    conn.register('d30_codes', trades[['ts_code']].drop_duplicates())
    try:
        prices = conn.execute('''SELECT d.ts_code, d.trade_date, d.close*a.adj_factor AS price
          FROM raw_daily d JOIN raw_adj_factor a USING(ts_code,trade_date)
          WHERE d.ts_code IN (SELECT ts_code FROM d30_codes)
          AND d.trade_date BETWEEN DATE '2015-09-01' AND DATE '2026-08-27'
        ''').df()
    finally:
        conn.unregister('d30_codes')
    calendar = pd.DatetimeIndex(repository.load_trade_dates(
        pd.Timestamp('2015-09-01').date(), pd.Timestamp('2026-08-27').date()))
    wide = prices.pivot(index='trade_date', columns='ts_code', values='price').reindex(calendar)
    returns = wide.pct_change(fill_method=None)
    rows = []
    for when, batch in trades.groupby('signal_date'):
        held = trades.loc[trades.entry_date.le(when) & trades.exit_date.gt(when)]
        codes = list(set(held.ts_code) | set(batch.ts_code))
        snapshot = correlation_snapshot(returns, when, codes)
        for index, trade in batch.iterrows():
            rows.append({'trade_index': index, **snapshot.loc[trade.ts_code].to_dict()})
    diag = trades.join(pd.DataFrame(rows).set_index('trade_index'))
    diag['corr_group'] = np.select(
        [diag.peer_count.eq(0), diag.max_corr.ge(.65)], ['unknown', 'high'], default='rest')
    diag['period'] = _period(diag.signal_date)
    summary = _group_summary(diag, ['period', 'corr_group'])
    gates = {}
    for period in ('2016-2020', '2021-2024'):
        part = summary.loc[summary.period.eq(period)].set_index('corr_group')
        enough = {'high', 'rest'}.issubset(part.index)
        if enough:
            high, rest = part.loc['high'], part.loc['rest']
            enough = bool(min(high.trades, rest.trades) >= 30 and min(high.dates, rest.dates) >= 10)
        gates[period] = bool(enough and high.stop_rate > rest.stop_rate and high.mean_return_pct < rest.mean_return_pct)
    drawdowns = drawdown_episodes(equity).head(5).copy()
    for index, episode in drawdowns.iterrows():
        part = diag.loc[diag.signal_date.between(episode.peak_date, episode.trough_date)]
        valid = part.loc[part.corr_group.ne('unknown')]
        drawdowns.loc[index, 'entry_trades'] = len(part)
        drawdowns.loc[index, 'covered_entry_trades'] = len(valid)
        drawdowns.loc[index, 'high_corr_share'] = valid.corr_group.eq('high').mean()
        drawdowns.loc[index, 'mean_entry_return_pct'] = part.return_pct.mean()
    decision = {'gates': gates, 'supports_separate_portfolio_experiment': all(gates.values()),
                'covered_trades': int(diag.corr_group.ne('unknown').sum()),
                'trade_count': len(diag), 'diagnostic_only': True,
                'limitations': ['executed closed trades only', 'two open tail positions excluded',
                                'correlation association does not establish causality']}
    return diag, summary, drawdowns, decision


def pressure_diagnosis(repository, events: pd.DataFrame, samples: int):
    features = load_pressure_features(repository.connection, events)
    work = events.merge(features, on=['ts_code','signal_date'], validate='one_to_one')
    eligible = (work.recent_down_days.ge(3) & work.old_down_days.ge(3)
                & work.prior_return10.lt(0) & np.isfinite(work.pressure_ratio))
    work['pressure_group'] = np.select([~eligible, work.pressure_ratio.lt(1)],
                                      ['ineligible','fading'], default='rest')
    selected = work.loc[eligible].copy()
    selected['period'] = _period(selected.signal_date)
    summary = _group_summary(selected, ['period','pressure_group'])
    match = selected.assign(candidate_id='fading_down_volume_v1',
        test_year=selected.signal_date.dt.year,
        score_group=np.where(selected.pressure_group.eq('fading'), 'high', 'rest'),
        industry=selected.historical_industry.replace('UNKNOWN', np.nan),
        complete=selected.return_pct, stress=selected.return_pct)
    # This study has closed outcomes only: no fabricated stress interpretation.
    matched = matched_high_deltas(match)
    matched = matched.loc[matched.outcome.eq('complete')].copy()
    daily = matched.groupby('signal_date').matched_delta.mean()
    raw = selected.groupby(['signal_date','pressure_group']).return_pct.mean().unstack()
    raw_daily = (raw.fading - raw.rest).dropna()
    yearly = daily.groupby(daily.index.year).agg(['mean','size']).reset_index()
    yearly.columns = ['year','matched_daily_effect_pp','matched_dates']
    comparisons = []
    for name, begin, end in [('discovery', '2016-01-04','2020-12-31'),
                             ('evaluation', '2021-01-01','2026-08-27')]:
        calendar = pd.DatetimeIndex(repository.load_trade_dates(
            pd.Timestamp(begin).date(), pd.Timestamp(end).date()))
        for kind, series in [('same_day', raw_daily), ('strict', daily)]:
            subset = series.loc[pd.Timestamp(begin):pd.Timestamp(end)]
            for block in (20,40):
                stats = calendar_bootstrap(subset, calendar, samples=samples, seed=7, block_length=block)
                comparisons.append({'period': name, 'matching': kind, **stats})
    comparisons = pd.DataFrame(comparisons)
    strict = comparisons.loc[comparisons.matching.eq('strict')]
    discovery = strict.loc[strict.period.eq('discovery') & strict.requested_block_length.eq(20)].iloc[0]
    evaluation = strict.loc[strict.period.eq('evaluation')]
    primary = evaluation.loc[evaluation.requested_block_length.eq(20)].iloc[0]
    years = yearly.loc[yearly.year.ge(2021), 'matched_daily_effect_pp']
    drop_best = (years.sum()-years.max())/(len(years)-1) if len(years)>1 else np.nan
    gates = {'discovery_positive': bool(discovery.estimate>0),
             'evaluation_effect_ge_0_20pp': bool(primary.estimate>=.2),
             'both_block_lower_positive': bool(evaluation.lower.gt(0).all()),
             'positive_years_ge_4_of_6': bool(years.gt(0).sum()>=4 and len(years)==6),
             'matched_dates_ge_100': bool(primary.observed_dates>=100),
             'drop_best_year_positive': bool(drop_best>0)}
    decision = {'gates': gates, 'necessary_event_gates_passed': all(gates.values()),
                'portfolio_replay_authorized': False,
                'total_closed_events': len(work), 'eligible_events': int(eligible.sum()),
                'matched_high_events': len(matched),
                'evaluation_effect_pp': float(primary.estimate),
                'evaluation_lower_pp': float(primary.lower), 'evaluation_upper_pp': float(primary.upper),
                'drop_best_year_effect_pp': float(drop_best),
                'positive_years': int(years.gt(0).sum()),
                'reason': 'complete rejected/open outcome audit required' if all(gates.values()) else 'event gate failed'}
    return work, summary, comparisons, yearly, decision


def run_study(output: Path = OUTPUT, samples: int = 1000):
    settings = QuantSettings.from_env()
    trade_path, equity_path = BASE/'trades.csv', BASE/'equity.csv'
    trades = pd.read_csv(trade_path, parse_dates=['signal_date','entry_date','exit_date'])
    events = pd.read_csv(CENSUS, parse_dates=['signal_date','entry_date','exit_date'])
    equity = pd.read_csv(equity_path, parse_dates=['trade_date'])
    for frame in (trades, events):
        if frame.duplicated(['ts_code','signal_date']).any():
            raise ValueError('duplicate stock-signal events')
        frame['is_stop'] = frame.exit_reason.eq('stop_loss')
        frame['is_win'] = frame.return_pct.gt(0)
    repository = QuantRepository(settings.db_path, read_only=True)
    try:
        print('[D30] correlation diagnosis', flush=True)
        diag, risk_groups, drawdowns, risk_decision = risk_diagnosis(repository, trades, equity)
        print('[D30] selling-pressure diagnosis', flush=True)
        pressure, pressure_groups, comparisons, yearly, pressure_decision = pressure_diagnosis(repository, events, samples)
        data_version = repository.data_version()
    finally:
        repository.close()
    output.mkdir(parents=True, exist_ok=True)
    for name, frame in {'risk_trades':diag, 'risk_groups':risk_groups, 'drawdowns':drawdowns,
                        'pressure_groups':pressure_groups, 'pressure_comparisons':comparisons,
                        'pressure_yearly':yearly}.items():
        frame.to_csv(output/f'{name}.csv', index=False)
    cache = settings.db_path.parent/'research_cache/d30-risk-pressure'
    cache.mkdir(parents=True, exist_ok=True)
    pressure.to_parquet(cache/'pressure_events.parquet', index=False)
    decisions = {'risk':risk_decision, 'pressure':pressure_decision,
                 'official_strategy':'recent_cohort_any_loss_cap5',
                 'forward_data_version':data_version}
    (output/'decision.json').write_text(json.dumps(_json_safe(decisions), ensure_ascii=False, indent=2), encoding='utf-8')
    audit = {
        'frozen_closed_trade_count': len(trades) == 577,
        'frozen_closed_event_count': len(events) == 19938,
        'risk_rows_preserved': len(diag) == len(trades),
        'pressure_rows_preserved': len(pressure) == len(events),
        'entry_after_signal': bool(trades.entry_date.gt(trades.signal_date).all()
                                   and events.entry_date.gt(events.signal_date).all()),
        'correlations_in_range': bool(diag.max_corr.dropna().between(-1-1e-12,1+1e-12).all()),
        'pressure_valid_features': bool(pressure.loc[pressure.pressure_group.ne('ineligible'),
                                                    'pressure_ratio'].gt(0).all()),
        'all_bootstrap_runs_valid': bool(comparisons.status.eq('ok').all()
                                        and comparisons.valid_draws.eq(samples).all()),
    }
    audit['passed'] = all(audit.values())
    (output/'audit.json').write_text(json.dumps(audit, indent=2), encoding='utf-8')
    if not audit['passed']:
        raise ValueError(f'D30 integrity audit failed: {audit}')
    sha = lambda p: hashlib.sha256(p.read_bytes()).hexdigest()
    manifest = {'version':'strategy-one.d30.v1', 'status':'complete',
                'evidence_status':'retrospective diagnostics; all years previously observed',
                'database_version':data_version,
                'input_hashes':{str(p):sha(p) for p in [trade_path,equity_path,CENSUS,output/'SPEC.md']},
                'code_sha256':sha(Path(__file__)), 'pressure_cache':str(cache/'pressure_events.parquet'),
                'pressure_cache_sha256':sha(cache/'pressure_events.parquet'),
                'bootstrap_samples':samples, 'seed':7,
                'audit':audit,
                'output_hashes':{p.name:sha(p) for p in sorted(output.glob('*.csv'))}}
    (output/'manifest.json').write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding='utf-8')
    return decisions


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, default=OUTPUT)
    parser.add_argument('--samples', type=int, default=1000)
    args = parser.parse_args()
    print(json.dumps(_json_safe(run_study(args.output,args.samples)), ensure_ascii=False, indent=2))
