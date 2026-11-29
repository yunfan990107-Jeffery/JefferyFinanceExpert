"""D54 causal industry strata and standardized forward event observations.

Adjusted-price outcomes with proportional costs are NOT broker/account PnL.
"""
import numpy as np
import pandas as pd
from numpy.lib.stride_tricks import sliding_window_view

from core.quant.engine.costs import CostModel
from core.quant.factors.double_up_five import DOUBLE_UP_FIVE_V1

GROUPS = ('early_up', 'established_up', 'extended_up', 'weak', 'range', 'unknown')
CONTRASTS = {
    'early_vs_range': (('early_up',), ('range',)),
    'established_vs_range': (('established_up',), ('range',)),
    'extended_vs_range': (('extended_up',), ('range',)),
    'weak_vs_range': (('weak',), ('range',)),
    'up_vs_other': (('early_up', 'established_up', 'extended_up'), ('range', 'weak')),
}


def raw_double5_hits(bars):
    """Exactly reproduce the cached factor's five-session start convention.

    Changing the warmup can change strict equality at floating MA boundaries.
    Do not silently redefine the frozen mother sample while testing sectors.
    """
    warm = bars.loc[pd.to_datetime(bars.trade_date).ge('2015-12-25')]
    params = {p.name: p.default for p in DOUBLE_UP_FIVE_V1.params}
    hits = DOUBLE_UP_FIVE_V1.compute(warm, params).hit.eq(True)
    return hits.reindex(bars.index, fill_value=False)


def classify_states(frame):
    """Mutually exclusive, fixed historical definitions; hot takes precedence."""
    known = frame.ready.eq(True)
    up = known & frame.up.eq(True)
    hot = up & (frame.return20.gt(.10) | frame.return60.gt(.20))
    early = up & ~hot & frame.up_age.le(20)
    return pd.Series(np.select(
        [~known, hot, early, up, known & frame.down.eq(True)],
        ['unknown', 'extended_up', 'early_up', 'established_up', 'weak'],
        default='range'), index=frame.index, name='group')


def sector_states(daily, cycles):
    keys = ['index_code', 'trade_date']
    if daily.duplicated(keys).any() or cycles.duplicated(keys).any():
        raise ValueError('duplicate sector input')
    if (pd.to_datetime(cycles.w_available) > pd.to_datetime(cycles.trade_date)).any():
        raise ValueError('future cycle availability')
    dates = pd.DatetimeIndex(sorted(pd.to_datetime(daily.trade_date).unique()))
    parts = []
    for code, raw in daily.groupby('index_code', sort=True):
        raw = raw.assign(trade_date=pd.to_datetime(raw.trade_date))
        g = raw.set_index('trade_date').reindex(dates)
        ret = g.daily_return
        price = 100 * (1 + ret.fillna(0)).cumprod()
        ma20, ma60 = price.rolling(20).mean(), price.rolling(60).mean()
        c = cycles.loc[cycles.index_code.eq(code)].set_index('trade_date').reindex(dates)
        ready = ret.rolling(65).count().eq(65) & c.w_ready.eq(True)
        up = (ready & price.gt(ma20) & ma20.gt(ma60) & ma20.gt(ma20.shift(5))
              & ma60.gt(ma60.shift(5)) & c.weekly_trend.eq(True))
        down = (ready & price.lt(ma20) & ma20.lt(ma60) & ma20.lt(ma20.shift(5))
                & ma60.lt(ma60.shift(5)))
        age = up.astype(int).groupby((~up).cumsum()).cumsum()
        f = pd.DataFrame(dict(index_code=code, trade_date=dates, price=price.to_numpy(),
            ma20=ma20.to_numpy(), ma60=ma60.to_numpy(), ready=ready.to_numpy(),
            up=up.to_numpy(), down=down.to_numpy(), up_age=age.to_numpy(),
            return20=price.pct_change(20, fill_method=None).to_numpy(),
            return60=price.pct_change(60, fill_method=None).to_numpy()))
        f['group'] = classify_states(f)
        parts.append(f)
    return pd.concat(parts, ignore_index=True)


def nonoverlap_events(signals, calendar, cooldown=21):
    """Shared stock clock, chosen before sector filters or future outcomes."""
    if signals.duplicated(['ts_code', 'trade_date']).any():
        raise ValueError('duplicate signal')
    dates = pd.DatetimeIndex(calendar)
    if dates.has_duplicates or not dates.is_monotonic_increasing or cooldown < 1:
        raise ValueError('invalid event calendar/cooldown')
    out = signals.copy()
    out['ordinal'] = dates.get_indexer(pd.to_datetime(out.trade_date))
    if out.ordinal.lt(0).any():
        raise ValueError('signal outside exchange calendar')
    keep = []
    for _, g in out.sort_values(['ts_code', 'trade_date']).groupby('ts_code', sort=True):
        last = -cooldown
        for row in g.itertuples():
            if row.ordinal - last >= cooldown:
                keep.append(row.Index)
                last = row.ordinal
    return out.loc[keep].reset_index(drop=True)


def price_labels(bars, calendar, *, slippage=None, costs=None):
    """All fixed-window observations, even where a trade would be obstructed.

    Never silently drop limit-locked exits: this is not a fill simulator.
    Missing calendar quotes invalidate the whole label instead of shortening it.
    """
    costs = costs or CostModel.load_defaults()
    slip = costs.slippage_rate if slippage is None else slippage
    if not 0 <= slip < 1 or bars.trade_date.duplicated().any():
        raise ValueError('invalid price label inputs')
    dates = pd.DatetimeIndex(calendar)
    if dates.has_duplicates or not dates.is_monotonic_increasing:
        raise ValueError('invalid label calendar')
    g = bars.assign(trade_date=pd.to_datetime(bars.trade_date)).set_index('trade_date').reindex(dates)
    n = len(dates)
    out = pd.DataFrame(dict(trade_date=dates,
        entry_date=pd.Series(dates).shift(-1), exit_date=pd.Series(dates).shift(-21)))
    fields = ['gross_return', 'net_return', 'close_gross_return', 'close_net_return',
              'drawdown', 'favorable', 'adverse']
    for field in fields:
        out[field] = np.nan
    buy_block = (g.is_suspended.ne(False) | g.is_entry_eligible.ne(True)
                 | g.open.ge(g.up_limit * (1 - 1e-9)) | g.up_limit.isna())
    sell_block = (g.is_suspended.ne(False) | g.open.le(g.down_limit * (1 + 1e-9))
                  | g.down_limit.isna())
    out['entry_obstacle'] = buy_block.shift(-1, fill_value=True).to_numpy()
    out['exit_obstacle'] = sell_block.shift(-21, fill_value=True).to_numpy()
    if n < 22:
        return out
    op = g.open.to_numpy(float) * g.adj_factor.to_numpy(float)
    cl = g.close.to_numpy(float) * g.adj_factor.to_numpy(float)
    opens = sliding_window_view(op[1:], 21)
    closes = sliding_window_view(cl[1:], 21)
    valid = (np.isfinite(opens).all(axis=1) & np.isfinite(closes).all(axis=1)
             & (opens > 0).all(axis=1) & (closes > 0).all(axis=1))
    gross = opens[:, -1] / opens[:, 0] - 1
    close_gross = closes[:, -1] / closes[:, 0] - 1
    cost_ratio = ((1 - slip) / (1 + slip)
        * (1 - costs.commission_rate - costs.stamp_duty_rate - costs.transfer_fee_rate)
        / (1 + costs.commission_rate + costs.transfer_fee_rate))
    path = np.column_stack([np.ones(len(opens)), closes[:, :20] / opens[:, :1], gross + 1])
    peak = np.maximum.accumulate(path, axis=1)
    values = np.column_stack([gross, (gross + 1) * cost_ratio - 1,
        close_gross, (close_gross + 1) * cost_ratio - 1,
        np.max(1 - path / peak, axis=1), path.max(axis=1) - 1, path.min(axis=1) - 1])
    values[~valid] = np.nan
    out.loc[:len(values)-1, fields] = values
    return out


def daily_contrasts(events, minimum_industries=3):
    """Within-industry stock equal weight, then industry equal weight, per day."""
    e = events.loc[events.group.ne('unknown') & events.index_code.notna()].copy()
    e['mean'] = e.net_return
    e['win'] = e.net_return.gt(0).astype(float).where(e.net_return.notna())
    e['excess'] = e.close_excess
    dates = pd.DatetimeIndex(sorted(events.trade_date.unique()), name='trade_date')
    rows = []
    for contrast, (high, low) in CONTRASTS.items():
        result = pd.DataFrame(index=dates)
        for metric in ('mean', 'win', 'excess'):
            for side, groups in [('high', high), ('low', low)]:
                sectors = e.loc[e.group.isin(groups)].groupby(['trade_date', 'index_code'])[metric].mean()
                by_day = sectors.groupby('trade_date')
                result[side + '_' + metric] = by_day.mean()
                result[side + '_n_' + metric] = by_day.count().reindex(dates).fillna(0).astype(int)
            good = (result['high_n_' + metric].ge(minimum_industries)
                    & result['low_n_' + metric].ge(minimum_industries))
            result[metric] = (result['high_' + metric] - result['low_' + metric]).where(good)
        rows.append(result.reset_index().assign(contrast=contrast))
    return pd.concat(rows, ignore_index=True)


def describe_group(frame):
    """Event-weighted descriptions; not the date/industry-weighted estimator."""
    values = frame.net_return.dropna()
    wins, losses = values.loc[values.gt(0)], values.loc[values.lt(0)]
    return dict(events=len(frame), mature=len(values),
        maturity_fraction=len(values)/len(frame) if len(frame) else np.nan,
        win_rate=values.gt(0).mean(), mean_return=values.mean(), median_return=values.median(),
        q05=values.quantile(.05), q95=values.quantile(.95),
        mean_win=wins.mean(), mean_loss=losses.mean(),
        payoff_ratio=wins.mean()/abs(losses.mean()) if len(losses) else np.nan,
        mean_drawdown=frame.drawdown.mean(), close_excess=frame.close_excess.mean(),
        mean_sector_return=frame.sector_return.mean(), mean_market_return=frame.market_return.mean(),
        entry_obstacle=frame.entry_obstacle.mean(), exit_obstacle=frame.exit_obstacle.mean(),
        industries=frame.index_code.nunique(), dates=frame.trade_date.nunique())
