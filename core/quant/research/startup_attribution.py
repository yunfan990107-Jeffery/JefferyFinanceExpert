"""D43 causal cost snapshots and fixed strong-baseline attribution functions."""
from dataclasses import asdict
import numpy as np
import pandas as pd
from core.quant.contracts import OrderSide
from core.quant.engine.backtest import BacktestEngine
from core.quant.engine.corporate_actions import CorporateActionBook
from core.quant.research.executable_exit_paths import FixedEntryPath
from core.quant.research.conditional_continuation import fit_pair, predict_pair
from core.quant.research.holding_state_exit import episode_weights
from core.quant.research.continuation_review import quality_metrics

MARKET = ['age', 'market_breadth60', 'market_change5']
MECHANICAL = ['age', 'stop_distance', 'volatility']
JOINT = [*MARKET, *MECHANICAL[1:]]
PRICE = ['current_return', 'peak_return', 'drawdown', 'distance5', 'distance20', 'momentum']
VOLUME = ['upper_shadow', 'up_volume_fraction10', 'volume_ratio5']
GROUPS = dict(market=MARKET, mechanical=MECHANICAL, joint=JOINT,
              price=[*JOINT, *PRICE], volume=[*JOINT, *VOLUME], full=[*JOINT, *PRICE, *VOLUME])
CONTRASTS = [('joint', 'market'), ('price', 'joint'), ('volume', 'joint'), ('full', 'joint')]
KEYS = ['episode_id', 'trade_date', 'age']
SNAPSHOT_COLUMNS = [*KEYS, 'average_cost', 'total_shares', 'pending_shares',
                    'cash_receivable', 'raw_close', 'stop_distance']


def snapshot_episode(entry, bars, calendar, actions, costs):
    """Replay only the causal prefix; open positions are NOT outcome labels."""
    history = bars.loc[bars.ts_code.eq(entry.ts_code)].sort_values('trade_date')
    future = history.loc[history.trade_date.ge(entry.entry_date)]
    last = future.iloc[min(4, len(future)-1)].trade_date
    prefix = history.loc[history.trade_date.between(entry.signal_date, last)]
    days = [d for d in calendar if entry.signal_date <= d <= last]
    original = FixedEntryPath(entry, prefix, 40, True)
    rows = []

    def observe(day, portfolio, market):
        orders = original(day, portfolio, market)
        position = portfolio.positions.get(entry.ts_code)
        bar = market.bar(day, entry.ts_code)
        if day >= entry.entry_date and position and position.total_shares > 0 and bar is not None:
            age = original.ordinals[day] - original.entry_ordinal + 1
            if age in (3, 5) and not original.requests and position.locked_shares == 0:
                rows.append(dict(episode_id=entry.episode_id, trade_date=str(day), age=age,
                    average_cost=position.average_cost, total_shares=position.total_shares,
                    pending_shares=position.pending_shares, cash_receivable=portfolio.cash_receivable,
                    raw_close=float(bar.close), stop_distance=float(bar.close)/(position.average_cost*.93)-1))
        return orders

    engine = BacktestEngine(prefix, 1e9, costs, corporate_actions=CorporateActionBook(actions))
    engine.market.dates = days
    result = engine.run(observe)
    buys = [f for f in result.fills if f.side == OrderSide.BUY]
    if len(buys) != 1 or buys[0].trade_date != entry.entry_date or buys[0].quantity != entry.quantity:
        raise ValueError('snapshot original buy mismatch: ' + entry.episode_id)
    return pd.DataFrame(rows, columns=SNAPSHOT_COLUMNS), pd.DataFrame([
        dict(episode_id=entry.episode_id, **asdict(buys[0]))])


def training_rows(panel, cutoff, features):
    final = pd.to_datetime(panel.maturity_date).groupby(panel.episode_id).transform('max')
    keep = final.lt(pd.Timestamp(cutoff)) & pd.to_datetime(panel.trade_date).lt(pd.Timestamp(cutoff))
    keep &= np.isfinite(panel[[*features, 'target']].to_numpy(float)).all(axis=1)
    return panel.loc[keep].copy()


def fit_models(panel):
    # Finite filtering common to ALL groups is essential for paired attribution.
    finite = np.isfinite(panel[[*GROUPS['full'], 'target']].to_numpy(float)).all(axis=1)
    predictions, audits, quality = [], [], []
    for year in range(2021, 2027):
        train = training_rows(panel, f'{year}-01-01', GROUPS['full'])
        test = panel.loc[finite & pd.to_datetime(panel.trade_date).dt.year.eq(year)].copy()
        if train.episode_id.nunique() < 100 or test.empty:
            raise ValueError('insufficient annual sample')
        weights = episode_weights(train).to_numpy(float)
        prior = float(np.average(train.target.lt(-.03), weights=weights))
        for name, features in GROUPS.items():
            model = fit_pair(train[features].to_numpy(float), train.target.to_numpy(float), weights, 'ridge')
            audits.append(dict(candidate_id=name, year=year, features=features, rows=len(train),
                episodes=train.episode_id.nunique(), weight_sum=float(weights.sum()), prior_risk=prior,
                max_state_date=str(pd.to_datetime(train.trade_date).max().date()),
                max_maturity_date=str(pd.to_datetime(train.maturity_date).max().date()), model=model))
            mean, risk = predict_pair(model, test[features].to_numpy(float))
            observed = test[[*KEYS, 'target']].copy()
            observed['candidate_id'] = name
            observed['year'] = year
            observed['mean_prediction'], observed['risk_prediction'] = mean, risk
            predictions.append(observed)
            quality.append(dict(candidate_id=name, year=year, rows=len(test), episodes=test.episode_id.nunique(),
                **quality_metrics(test.target.to_numpy(float), mean, risk,
                                  episode_weights(test).to_numpy(float), prior)))
    return pd.concat(predictions, ignore_index=True), audits, pd.DataFrame(quality)


def risk_strata(frame):
    """Contemporaneous discrimination; outcome quantile used only diagnostically."""
    rows = []
    tail = frame.target.quantile(.9)
    for (day, age), group in frame.groupby(['trade_date', 'age']):
        if len(group) < 10:
            continue
        lo, hi = group.risk_prediction.quantile([.2, .8])
        if not np.isfinite([lo, hi]).all() or hi <= lo:
            continue
        low, high = group.loc[group.risk_prediction.le(lo)], group.loc[group.risk_prediction.ge(hi)]
        tail_count = int(group.target.ge(tail).sum())
        rows.append(dict(trade_date=day, age=age, risk_gap=high.target.lt(-.03).mean()-low.target.lt(-.03).mean(),
            return_gap=low.target.mean()-high.target.mean(), low_mean=low.target.mean(), high_mean=high.target.mean(),
            low_risk=low.target.lt(-.03).mean(), high_risk=high.target.lt(-.03).mean(),
            low_count=len(low), high_count=len(high),
            tail_retained=int(low.target.ge(tail).sum()), tail_total=tail_count))
    columns = ['trade_date', 'risk_gap', 'return_gap', 'low_mean', 'high_mean', 'low_risk',
               'high_risk', 'low_count', 'high_count', 'tail_retained', 'tail_total', 'age_groups']
    if not rows:
        return pd.DataFrame(columns=columns)
    aggregation = {c: (c, 'mean') for c in columns[1:7]}
    aggregation.update({c: (c, 'sum') for c in columns[7:-1]})
    return pd.DataFrame(rows).groupby('trade_date', as_index=False).agg(**aggregation, age_groups=('age', 'size'))


def paired_brier(candidate, baseline):
    if candidate.duplicated(KEYS).any() or baseline.duplicated(KEYS).any():
        raise ValueError('duplicate state')
    paired = candidate[KEYS+['target', 'risk_prediction']].merge(
        baseline[KEYS+['target', 'risk_prediction']], on=KEYS, how='outer',
        suffixes=('_c', '_b'), indicator=True, validate='one_to_one')
    if not paired._merge.eq('both').all() or not np.array_equal(paired.target_c, paired.target_b):
        raise ValueError('paired state mismatch')
    y = paired.target_c.lt(-.03).astype(float)
    paired['improvement'] = (y-paired.risk_prediction_b)**2 - (y-paired.risk_prediction_c)**2
    return paired.groupby(['trade_date','age'], as_index=False).improvement.mean().groupby(
        'trade_date', as_index=False).improvement.mean()


def calibration(frame):
    frame = frame.copy()
    frame['weight'] = episode_weights(frame)
    frame['bin'] = np.minimum((frame.risk_prediction*10).astype(int), 9)
    rows = []
    for bin_id, group in frame.groupby('bin'):
        rows.append(dict(bin=int(bin_id), rows=len(group), weight=group.weight.sum(),
            predicted=np.average(group.risk_prediction, weights=group.weight),
            observed=np.average(group.target.lt(-.03), weights=group.weight)))
    return pd.DataFrame(rows)


def increment_gate(quality, baseline_quality, contrasts, strata):
    checks = dict(brier_better_at_least4years=False)
    if not quality.empty and not baseline_quality.empty:
        merged = quality.merge(baseline_quality, on='year', suffixes=('_c', '_b'), validate='one_to_one')
        checks['brier_better_at_least4years'] = int(merged.risk_brier_c.lt(merged.risk_brier_b).sum()) >= 4
    for name, frame in [('brier', contrasts.loc[contrasts.metric.eq('brier')] if 'metric' in contrasts else contrasts),
                        ('strata_increment', contrasts.loc[contrasts.metric.eq('risk_gap')] if 'metric' in contrasts else contrasts),
                        ('risk_strata', strata)]:
        for period in ['full','2021-2024','2025-2026']:
            rows = frame.loc[frame.period.eq(period)] if 'period' in frame else frame
            checks[name+'_'+period+'_positive'] = len(rows)==1 and bool(pd.to_numeric(rows.estimate, errors='coerce').iloc[0]>0)
        full = frame.loc[frame.period.eq('full')] if 'period' in frame else frame
        checks[name+'_full_robust'] = len(full)==1 and all(
            bool(test(pd.to_numeric(full[col], errors='coerce').iloc[0])) for col,test in [
                ('lower', lambda x:x>0), ('holm_p', lambda x:x<.05), ('observed_dates', lambda x:x>=100)])
    return dict(passed=bool(all(checks.values())), checks=checks)
