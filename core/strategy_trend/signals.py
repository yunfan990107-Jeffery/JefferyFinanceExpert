"""Causal, daily-bar proxies for five independent breakout screens."""
import numpy as np
import pandas as pd


FILTERS = ('near_pivot', 'volume', 'contraction', 'weekly', 'industry')


def completed_week_ends(calendar):
    days = pd.DatetimeIndex(calendar).astype('datetime64[ns]')
    return pd.DatetimeIndex(pd.Series(days).groupby(days.to_period('W-FRI')).max())


def weekly_state(dates, close, week_ends, signals):
    weekly = pd.Series(close.to_numpy(), index=pd.DatetimeIndex(dates)).reindex(week_ends)
    average = weekly.rolling(30, min_periods=30).mean()
    data = pd.DataFrame(dict(week_source_day=week_ends, average=average.to_numpy(),
                             older=average.shift(4).to_numpy()))
    state = pd.merge_asof(pd.DataFrame({'signal_date': signals.to_numpy()}), data,
                          left_on='signal_date', right_on='week_source_day', allow_exact_matches=False,
                          tolerance=pd.Timedelta(days=14))
    return state


def scan_stock(stock, calendar, *, week_ends=None):
    valid = (stock.is_suspended.eq(False) & stock.is_tradable.eq(True)
             & np.isfinite(stock.continuous_close) & stock.continuous_close.gt(0))
    bars = stock.loc[valid].sort_values('trade_date').reset_index(drop=True)
    dates = pd.to_datetime(bars.trade_date).astype('datetime64[ns]')
    close = bars.continuous_close
    pivot = close.shift().rolling(60, min_periods=60).max()
    breakout = close.gt(pivot)
    mask = breakout & ~breakout.shift(fill_value=False) & pivot.shift().notna()
    mask &= bars.is_entry_eligible.eq(True) & bars.is_st_approx.eq(False)
    out = pd.DataFrame(dict(ts_code=bars.ts_code[mask], signal_date=dates[mask], pivot=pivot[mask],
                            signal_close=close[mask])).reset_index(drop=True)
    if out.empty:
        return out.assign(**{name: pd.Series(dtype='boolean') for name in FILTERS[:-1]},
                          week_source_day=pd.Series(dtype='datetime64[ns]'))
    out['near_pivot'] = out.signal_close.le(1.03*out['pivot'])
    volume = bars.volume_shares.where(np.isfinite(bars.volume_shares) & bars.volume_shares.gt(0))
    vol_ref = volume.shift().rolling(20, min_periods=20).mean()
    out['volume'] = pd.array(volume.ge(1.5*vol_ref).where(vol_ref.notna() & volume.notna())[mask], dtype='boolean')
    past = close.shift().rolling(10, min_periods=10)
    width = past.max()/past.min()-1
    volume10 = volume.shift().rolling(10, min_periods=10).mean()
    older_width, older_volume = width.shift(10), volume10.shift(10)
    usable = older_width.gt(0) & width.notna() & older_volume.notna() & volume10.notna()
    compressed = (width.le(.65*older_width) & volume10.le(.8*older_volume)).where(usable)
    out['contraction'] = pd.array(compressed[mask], dtype='boolean')
    weekly = weekly_state(dates, close, completed_week_ends(calendar) if week_ends is None else week_ends,
                          out.signal_date)
    out['week_source_day'] = weekly.week_source_day
    out['weekly'] = pd.array((weekly.average.ge(weekly.older) & out.signal_close.gt(weekly.average)
                              & out.signal_close.le(1.15*weekly.average)).where(weekly.older.notna()
                                                                               & weekly.average.notna()), dtype='boolean')
    return out


def industry_confirmation(sector):
    fields = ['breadth20', 'breadth_change5', 'return20', 'return60']
    ready = sector.ready120.eq(True) & sector.quoted_members.ge(10) & np.isfinite(sector[fields]).all(axis=1)
    hit = (sector.breadth20.le(.50) & sector.breadth_change5.ge(.10)
           & sector.return20.le(.05) & sector.return60.le(.10))
    return hit.where(ready).astype('boolean')
