"""Reusable price/volume hypotheses; every value is available at today's close.

Not an implementation of the copyrighted Alpha101 set. Rolling features below
are transparent research definitions inspired by those operators and standard
indicators. RSI/ATR use recursive smoothing, seeded at the first observation;
120 observations are discarded to avoid relying on the seed.
"""
from __future__ import annotations

import numpy as np
import pandas as pd

TRIGGERS = ('upper_shadow','climax','engulfing','fractal','macd_div','rsi_div',
            'rsi_fall','kdj_cross','macd_cross_down','obv_div','distribution',
            'channel5','channel10','chandelier','ma10','ma20','failed_breakout',
            'two_exhaustion')
BITS = {name:1 << i for i,name in enumerate(TRIGGERS)}


def confirmed_peaks(values: pd.Series, right: int = 2) -> pd.Series:
    """Strict symmetric pivot, published right bars AFTER the pivot."""
    pivot=values.shift(right)
    found=pd.Series(True,index=values.index)
    for lag in range(2*right+1):
        if lag != right:
            found &= pivot.gt(values.shift(lag))
    return found


def peak_divergence(price, oscillator, right=2):
    confirmed=confirmed_peaks(price,right)
    p=price.shift(right).where(confirmed)
    o=oscillator.shift(right).where(confirmed)
    prior_p=p.ffill().shift(); prior_o=o.ffill().shift()
    return confirmed & p.gt(prior_p) & o.lt(prior_o)


def build_broad_state(bars: pd.DataFrame) -> pd.DataFrame:
    keys=['ts_code','trade_date']
    if bars.duplicated(keys).any():
        raise ValueError('duplicate stock date')
    frames=[]
    for _,part in bars.sort_values(keys).groupby('ts_code',sort=False):
        part=part.reset_index(drop=True)
        c=part.continuous_close.astype(float)
        scale=c/part.close
        o,h,l=(part[k]*scale for k in ('open','high','low'))
        v=part.volume_shares.astype(float); prev=c.shift(); ret=c.pct_change(fill_method=None)
        spread=(h-l).replace(0,np.nan)
        out=part[keys].copy(); f={}
        for w in (1,3,5,10,20,60): f[f'return{w}']=c/c.shift(w)-1
        for w in (5,10,20,60):
            ma=c.rolling(w).mean()
            f[f'distance{w}']=c/ma-1
            f[f'slope{w}']=ma/ma.shift(5)-1
        for w in (10,20):
            f[f'efficiency{w}']=(c-c.shift(w))/c.diff().abs().rolling(w).sum().replace(0,np.nan)
        for w in (20,60):
            lo=l.rolling(w).min(); hi=h.rolling(w).max()
            f[f'position{w}']=(c-lo)/(hi-lo).replace(0,np.nan)
        priorvol=v.shift().rolling(5).mean()
        f['volume1_5']=v/priorvol.replace(0,np.nan)
        f['volume1_20']=v/v.shift().rolling(20).mean().replace(0,np.nan)
        f['volume5_20']=v.rolling(5).mean()/v.rolling(20).mean().replace(0,np.nan)
        up=v.where(ret.gt(0),0).rolling(10).sum()
        down=v.where(ret.lt(0),0).rolling(10).sum()
        f['up_volume_share10']=up/(up+down).replace(0,np.nan)
        f['up_days10']=ret.gt(0).rolling(10).mean()
        f['price_volume_corr10']=ret.rolling(10).corr(v.pct_change(fill_method=None))
        f['signed_volume10']=(np.sign(ret)*v).rolling(10).sum()/v.rolling(10).sum().replace(0,np.nan)
        f['illiquidity20']=(ret.abs()/(part.close*v).replace(0,np.nan)).rolling(20).mean()
        tr=pd.concat([h-l,(h-prev).abs(),(l-prev).abs()],axis=1).max(axis=1)
        atr=tr.ewm(alpha=1/14,adjust=False).mean()
        f['atr_pct']=atr/c
        f['volatility20']=ret.rolling(20).std()
        f['downside20']=ret.clip(upper=0).pow(2).rolling(20).mean().pow(.5)
        f['compression']=ret.rolling(5).std()/ret.rolling(20).std().replace(0,np.nan)
        f['range_pct']=(h-l)/prev
        f['upper_shadow']=(h-pd.concat([o,c],axis=1).max(axis=1))/spread
        f['lower_shadow']=(pd.concat([o,c],axis=1).min(axis=1)-l)/spread
        f['body']=(c-o)/spread
        f['close_location']=(c-l)/spread
        f['gap']=o/prev-1
        f['intraday']=c/o-1
        f['overnight_share5']=(o/prev-1).rolling(5).sum()-f['intraday'].rolling(5).sum()
        delta=c.diff(); gain=delta.clip(lower=0).ewm(alpha=1/14,adjust=False).mean()
        loss=(-delta.clip(upper=0)).ewm(alpha=1/14,adjust=False).mean()
        rsi=100*gain/(gain+loss).replace(0,np.nan)
        f['rsi14']=rsi; f['rsi_change3']=rsi-rsi.shift(3)
        dif=c.ewm(span=12,adjust=False).mean()-c.ewm(span=26,adjust=False).mean()
        hist=dif-dif.ewm(span=9,adjust=False).mean()
        f['macd_level']=dif/c; f['macd_hist']=hist/c; f['macd_accel']=hist.diff(3)/c
        rsv=100*(c-l.rolling(9).min())/(h.rolling(9).max()-l.rolling(9).min()).replace(0,np.nan)
        k=rsv.ewm(alpha=1/3,adjust=False).mean(); d=k.ewm(alpha=1/3,adjust=False).mean()
        f['kdj_j']=3*k-2*d; f['kdj_change']=f['kdj_j'].diff(3)
        money=((2*c-h-l)/spread*v).rolling(20).sum()/v.rolling(20).sum().replace(0,np.nan)
        f['cmf20']=money
        obv=(np.sign(ret).fillna(0)*v).cumsum()
        f['obv_impulse5']=obv.diff(5)/v.rolling(20).sum().replace(0,np.nan)
        f['breakout20']=(c-h.shift().rolling(20).max())/atr
        f['pullback20']=(h.rolling(20).max()-c)/atr
        f['volume_drydown']=v.where(ret.lt(0)).rolling(10,min_periods=2).mean()/v.rolling(10).mean().replace(0,np.nan)
        f['amplitude_efficiency']=(c-c.shift(5)).abs()/tr.rolling(5).sum().replace(0,np.nan)
        nearhigh=h.ge(h.rolling(20).max()*.98)
        x={}
        x['upper_shadow']=nearhigh & f['upper_shadow'].ge(.5) & f['volume1_5'].ge(1.2)
        x['climax']=nearhigh & f['volume1_5'].ge(2) & f['close_location'].lt(.5)
        x['engulfing']=c.lt(o) & c.shift().gt(o.shift()) & o.ge(c.shift()) & c.le(o.shift())
        x['fractal']=confirmed_peaks(h,2)
        x['macd_div']=peak_divergence(c,dif)
        x['rsi_div']=peak_divergence(c,rsi)
        x['obv_div']=peak_divergence(c,obv)
        x['rsi_fall']=rsi.lt(70)&rsi.shift().ge(70)
        x['kdj_cross']=k.lt(d)&k.shift().ge(d.shift())&k.shift().ge(70)
        x['macd_cross_down']=hist.lt(0)&hist.shift().ge(0)
        x['distribution']=ret.le(-.03)&f['volume1_5'].ge(1.5)
        x['channel5']=c.lt(l.shift().rolling(5).min())
        x['channel10']=c.lt(l.shift().rolling(10).min())
        x['chandelier']=c.lt(h.rolling(22).max()-3*tr.ewm(alpha=1/22,adjust=False).mean())
        x['ma10']=c.lt(c.rolling(10).mean())
        x['ma20']=c.lt(c.rolling(20).mean())
        x['failed_breakout']=c.shift().gt(h.shift(2).rolling(20).max())&c.lt(h.shift(2).rolling(20).max())
        x['two_exhaustion']=(x['upper_shadow'].astype(int)+x['climax'].astype(int)+x['macd_div'].astype(int)+x['rsi_div'].astype(int)).ge(2)
        warm=np.arange(len(part))<119
        for name,values in f.items():
            out['f_'+name]=values.replace([np.inf,-np.inf],np.nan).mask(warm).astype('float32')
        bits=np.zeros(len(part),dtype=np.uint32)
        for name,values in x.items(): bits |= np.where(values & ~warm,BITS[name],0).astype(np.uint32)
        out['exit_bits']=bits
        frames.append(out)
    return pd.concat(frames,ignore_index=True)
