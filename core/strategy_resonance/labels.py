"""Signal-time labels only; no outcomes, portfolio decisions or future joins."""
import numpy as np
import pandas as pd

KEYS = ['ts_code', 'trade_date']
HYPOTHESES = ('H1', 'H2', 'H3', 'H4', 'H5')


def checked(frame):
    if any(str(c).startswith(('future_', 'outcome_', 'label_', 'return_', 'mark_return_')) for c in frame):
        raise ValueError('outcome columns forbidden')
    work = frame.copy().reset_index(drop=True)
    work['trade_date'] = pd.to_datetime(work.trade_date).dt.date
    if work.duplicated(KEYS).any():
        raise ValueError('duplicate stock/date')
    return work


def recent(values, ordinal, days, horizon):
    """Kleene OR over strictly earlier market days, not previous N quotes."""
    values = pd.Series(values, dtype='boolean')
    yes = ordinal[values.fillna(False).to_numpy(bool)]
    unknown = ordinal[values.isna().to_numpy()]
    ix = np.searchsorted(yes, ordinal, side='left') - 1
    source = np.where(ix >= 0, yes[np.maximum(ix, 0)], -1) if len(yes) else np.full(len(ordinal), -1)
    hit = (source >= 0) & (ordinal - source <= horizon)
    missing = ordinal < horizon
    if len(unknown):
        ui = np.searchsorted(unknown, ordinal, side='left') - 1
        missing |= (ui >= 0) & (ordinal - unknown[np.maximum(ui, 0)] <= horizon)
    result = pd.Series(False, index=range(len(ordinal)), dtype='boolean')
    result.loc[missing] = pd.NA
    result.loc[hit] = True
    dates = [days[s] if h else None for s, h in zip(source, hit)]
    return result, dates


def stock_labels(panel, calendar):
    work = checked(panel)
    if work.empty or work.ts_code.nunique() != 1 or not work.trade_date.is_monotonic_increasing:
        raise ValueError('one ordered stock required')
    days = pd.DatetimeIndex(calendar)
    if days.has_duplicates or not days.is_monotonic_increasing:
        raise ValueError('invalid calendar')
    dates = list(days.date)
    mapping = {d: i for i, d in enumerate(dates)}
    if not work.trade_date.isin(mapping).all():
        raise ValueError('quote outside calendar')
    ordinal = work.trade_date.map(mapping).to_numpy(int)
    for field in ('red', 'flip', 'b1', 'b2'):
        work[field] = work[field].astype('boolean')
    result = work.copy()
    result['H1'], result['H4'] = work.flip, work.b2
    prior_flip, flip_dates = recent(work.flip, ordinal, dates, 3)
    result['H2'] = prior_flip & work.red & ~work.flip
    result['H3'], b1_dates = recent(work.b1, ordinal, dates, 5)
    result['H5'], b2_dates = recent(work.b2, ordinal, dates, 5)
    source_dates = dict(H1=list(work.trade_date), H2=flip_dates, H3=b1_dates,
                        H4=list(work.trade_date), H5=b2_dates)
    for h in HYPOTHESES:
        hit = result[h].fillna(False).to_numpy(bool)
        result[h+'_source_date'] = [d if ok else None for d, ok in zip(source_dates[h], hit)]
        result[h+'_unknown_reason'] = np.where(result[h].isna(),
            'incomplete_earlier_market_window_or_source', '')
    return result


def join_candidates(candidates, prices, labels):
    candidates, prices, labels = (checked(f) for f in (candidates, prices, labels))
    price_fields = [c for c in ('close', 'continuous_close', 'continuous_high', 'continuous_low') if c in prices]
    reference = candidates[KEYS].merge(prices[KEYS+price_fields], on=KEYS,
                                       how='left', validate='one_to_one')
    joined = reference.merge(labels, on=KEYS, how='left', validate='one_to_one',
                              suffixes=('_reference', ''), indicator=True)
    if not joined['_merge'].eq('both').all():
        raise ValueError('missing signal source')
    for field in price_fields:
        if not np.isclose(joined[field+'_reference'], joined[field], atol=1e-8, rtol=1e-10).all():
            raise ValueError('candidate price identity differs: '+field)
    clean = joined.drop(columns=['_merge', *[f+'_reference' for f in price_fields]])
    return candidates.merge(clean, on=KEYS, how='left', validate='one_to_one')
