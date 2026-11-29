"""D49 past-only annual exposure calibration; never rescale realised returns."""
import numpy as np
import pandas as pd

PERIODS = [('full',2021,2026),('2021-2024',2021,2024),('2025-2026',2025,2026)]


def annual_weights(add, original, years):
    frames = []
    for frame in [add,original]:
        frame = frame[['trade_date','exposure']].copy()
        frame.trade_date = pd.to_datetime(frame.trade_date)
        if frame.trade_date.duplicated().any() or not np.isfinite(frame.exposure).all():
            raise ValueError('invalid calibration dates/exposures')
        if not frame.exposure.between(0,1+1e-9).all():
            raise ValueError('calibration exposure outside unlevered bounds')
        frames.append(frame.set_index('trade_date').sort_index())
    add, original = frames
    if not add.index.equals(original.index):
        raise ValueError('calibration calendars differ')
    rows = []
    for year in years:
        keep = (add.index.year >= 2016)&(add.index < pd.Timestamp(year,1,1))
        a,b = add.loc[keep],original.loc[keep]
        if len(a) < 2 or b.exposure.mean() <= 0:
            raise ValueError('insufficient past calibration exposure')
        rows.append(dict(year=year,weight=float(np.clip(.1*a.exposure.mean()/b.exposure.mean(),.05,.1)),
            training_first=str(a.index.min().date()),training_last=str(a.index.max().date()),
            observations=len(a),past_add_exposure=float(a.exposure.mean()),past_original_exposure=float(b.exposure.mean())))
    return pd.DataFrame(rows)


class AnnualWeightExecutor:
    """One original order at a frozen annual target; no new adds or rebalances."""
    def __init__(self,provider,*,raw,weights):
        if any(not np.isfinite(w) or not .05 <= w <= .10 for w in weights.values()):
            raise ValueError('invalid annual weight')
        self.provider,self.raw,self.weights = provider,raw,weights
        self.context = []

    def __call__(self,day,portfolio,market):
        if day.year >= 2021 and day.year not in self.weights:
            raise ValueError('missing frozen calibration year')
        weight = self.weights[day.year] if day.year >= 2021 else .05
        self.raw._target_weight = weight
        raw_nav = portfolio.equity(market.close_prices(day,'close'))
        self.context.append(dict(trade_date=day,weight=weight,raw_sizing_nav=raw_nav,
            cash=portfolio.cash,cash_receivable=portfolio.cash_receivable,
            cost_value=sum(p.cost_amount for p in portfolio.positions.values())))
        return self.provider(day,portfolio,market)


def period_curve(curve,lo,hi):
    dates = pd.to_datetime(curve.trade_date)
    eligible = np.flatnonzero(dates.dt.year.between(lo,hi))
    if not len(eligible):
        raise ValueError('empty evaluation period')
    return curve.iloc[max(0,int(eligible[0])-1):int(eligible[-1])+1].reset_index(drop=True)


def period_metrics(curve,lo,hi):
    selected = period_curve(curve,lo,hi)
    values = selected.equity.to_numpy(float)
    if len(values) < 2 or not np.isfinite(values).all() or (values <= 0).any():
        raise ValueError('invalid evaluation curve')
    returns = values[1:]/values[:-1]-1
    annual = float((values[-1]/values[0])**(252/len(returns))-1)
    dd = float((1-values/np.maximum.accumulate(values)).max())
    return dict(annualized_return=annual,max_drawdown=dd,total_return=float(values[-1]/values[0]-1),
        calmar=annual/dd if dd > 0 else np.nan,annualized_volatility=float(returns.std(ddof=1)*np.sqrt(252)),
        expected_shortfall5=float(np.sort(returns)[:max(1,int(np.ceil(.05*len(returns))))].mean()),
        return_days=len(returns))
