"""D53 future path descriptions; never inputs to prelaunch signals."""
import numpy as np
import pandas as pd
from numpy.lib.stride_tricks import sliding_window_view


def build_labels(daily):
    data=daily.copy();data.trade_date=pd.to_datetime(data.trade_date)
    if data.duplicated(['index_code','trade_date']).any():
        raise ValueError('duplicate launch label input')
    dates=pd.DatetimeIndex(sorted(data.trade_date.unique()),name='trade_date');parts=[]
    for code,g in data.groupby('index_code',sort=True):
        g=g.set_index('trade_date').reindex(dates);out=pd.DataFrame(dict(index_code=code,trade_date=dates))
        for n in (20,60):
            columns=[f'return{n}',f'excess{n}',f'drawdown{n}',f'favorable{n}',f'adverse{n}',f'hit10_{n}']
            for column in columns:
                out[column]=np.nan
            out[f'target{n}']=pd.Series(dates).shift(-(n+1)).to_numpy()
            if len(g)<n+2:
                continue
            returns=sliding_window_view(g.daily_return.to_numpy(float),n)[2:]
            market=sliding_window_view(g.market_return.to_numpy(float),n)[2:]
            valid=np.isfinite(returns).all(axis=1)&np.isfinite(market).all(axis=1)
            path=np.cumprod(1+returns,axis=1);with_entry=np.column_stack([np.ones(len(path)),path])
            high=np.maximum.accumulate(with_entry,axis=1)
            total=path[:,-1]-1;excess=total-(np.prod(1+market,axis=1)-1)
            hit=path>=1.10
            values=np.column_stack([total,excess,np.max(1-with_entry/high,axis=1),
                with_entry.max(axis=1)-1,with_entry.min(axis=1)-1,
                np.where(hit.any(axis=1),hit.argmax(axis=1)+1,np.nan)])
            values[~valid,:]=np.nan
            out.loc[out.index[:len(values)],columns]=values
        good=out[['return60','excess60','drawdown60']].notna().all(axis=1)
        out['launch60']=((out.return60.ge(.15)&out.excess60.ge(.05)&out.drawdown60.le(.10)).astype(float)).where(good)
        parts.append(out)
    return pd.concat(parts,ignore_index=True)
