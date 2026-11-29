"""Fixed twelve-condition anchors fed into existing causal confirmation rules."""
from datetime import date

import pandas as pd

from core.strategy_three.signals import confirmation_signals

MODES = ('recovery', 'b2_proxy')
FEATURES = ['trade_date', 'continuous_close', 'continuous_high', 'continuous_low',
    'continuous_open', 'volume_shares', 'prior_volume5', 'ma5', 'white_line',
    'yellow_line', 'j_value', 'daily_return', 'is_entry_eligible']


def confirmed_entries(stock, calendar, *, mode, cutoff=date(2026, 7, 3)):
    if mode not in MODES:
        raise ValueError('unregistered confirmation branch')
    work = stock.reset_index(drop=True).copy()
    if work.ts_code.nunique() != 1:
        raise ValueError('one stock required')
    work['trade_date'] = pd.to_datetime(work.trade_date).dt.date
    sessions = [pd.Timestamp(d).date() for d in calendar]
    positions = {d: i for i, d in enumerate(sessions)}
    mask = work.strict12_proxy & work.trade_date.le(cutoff)
    view = work[FEATURES].copy()
    view['is_entry_eligible'] = (work.is_entry_eligible & work.is_tradable &
        work.research_eligible & ~work.is_st_approx & work.c12_risk & work.trade_date.le(cutoff))
    result = confirmation_signals(view, mask, sessions, mode='normal' if mode == 'recovery' else 'b2')
    hits = pd.DataFrame(dict(ts_code=work.ts_code, trade_date=work.trade_date,
        hit=result.hit.to_numpy(bool), setup_date=result.setup_date,
        setup_age=result.setup_age.to_numpy(float)))
    setups = work.loc[mask, ['ts_code', 'trade_date']].rename(columns={'trade_date': 'setup_date'}).copy()
    confirmed = set(hits.loc[hits.hit, 'setup_date'])
    setups['formed_confirmation'] = setups.setup_date.isin(confirmed)
    limit = 5 if mode == 'recovery' else 3
    last = max((i for i, d in enumerate(sessions) if d <= cutoff), default=-1)
    setups['window_incomplete_at_cutoff'] = [positions[d] + limit > last and d not in confirmed for d in setups.setup_date]
    setups['mode'] = mode
    assert int(hits.hit.sum()) == len(confirmed) == int(setups.formed_confirmation.sum())
    assert (hits.loc[hits.hit, 'setup_age'] >= 1).all()
    return hits, setups.reset_index(drop=True)
