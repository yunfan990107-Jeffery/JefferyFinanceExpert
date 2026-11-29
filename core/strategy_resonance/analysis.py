"""Frozen-feature controls and pre-reserved testing family."""
import numpy as np
import pandas as pd

from core.strategy_two.analysis import holm

FEATURES = ['rank_pct', 'vol20_pct', 'depth_pct']


def match_controls(frame, hypothesis):
    rows = []
    valid = frame.loc[frame.industry.notna() & frame[FEATURES].notna().all(axis=1)]
    for (day, industry), group in valid.groupby(['signal_date', 'industry'], sort=True):
        controls = group.loc[group[hypothesis].eq(False).fillna(False)]
        for target in group.loc[group[hypothesis].eq(True).fillna(False)].to_dict('records'):
            if controls.empty:
                continue
            distance = (controls[FEATURES]-pd.Series({k: target[k] for k in FEATURES})).abs().sum(axis=1)
            chosen = controls.assign(distance=distance).sort_values(['distance', 'ts_code']).head(5)
            for r in chosen.itertuples():
                rows.append(dict(signal_date=day, target_code=target['ts_code'], control_code=r.ts_code,
                                 weight=1/len(chosen), distance=r.distance))
    return pd.DataFrame(rows, columns=['signal_date', 'target_code', 'control_code', 'weight', 'distance'])


def testing_family(old, new):
    rows = [dict(test_id='old_'+r.account, phase='old_brick', p_value=r.p_centered) for r in old.itertuples()]
    rows += [dict(test_id=f'{r.hypothesis}_{r.slippage_bp}_{r.metric}', phase='event', p_value=r.p_value)
             for r in new.itertuples()]
    rows += [dict(test_id=f'reserved_{i}', phase='account_reserved', p_value=1.) for i in range(16)]
    result = pd.DataFrame(rows)
    if len(result) != 40:
        raise ValueError('expected fixed 40-slot family')
    result['holm40'] = holm(result.p_value.tolist(), family_size=40)
    return result


def block_interval(values, dates, calendar, samples=5000):
    """Ratio of date-block sums/counts, not zero-padded event means."""
    if len(values) < 2 or len(set(dates)) < 2:
        return dict(estimate=float(np.mean(values)) if len(values) else np.nan,
                    low=np.nan, high=np.nan, p_value=1.)
    daily = pd.DataFrame({'date': dates, 'value': values}).groupby('date').value.agg(['sum', 'count'])
    daily = daily.reindex(calendar, fill_value=0)
    x, n = daily['sum'].to_numpy(float), daily['count'].to_numpy(float)
    length = min(60, len(x))
    rng = np.random.default_rng(20261102)
    draws = []
    for _ in range(samples):
        starts = rng.integers(0, len(x)-length+1, size=int(np.ceil(len(x)/length)))
        ix = (starts[:, None]+np.arange(length)).ravel()[:len(x)]
        if n[ix].sum():
            draws.append(x[ix].sum()/n[ix].sum())
    estimate = float(np.mean(values))
    draws = np.asarray(draws)
    low, high = np.quantile(draws, [.025, .975])
    p = (1+int((np.abs(draws-estimate) >= abs(estimate)).sum()))/(1+len(draws))
    return dict(estimate=estimate, low=float(low), high=float(high), p_value=float(p))
