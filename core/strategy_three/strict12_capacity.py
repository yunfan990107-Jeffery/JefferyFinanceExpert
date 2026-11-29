"""Registered funded capacity configurations; frozen entry/exit code is reused."""
import math

import pandas as pd

from core.strategy_three.strict12_account import Strict12Account
from core.strategy_two.analysis import holm


def account_specs():
    return [dict(name=f'{e}_{p}_n{n}_{b}', entry=e, policy=p, bp=b,
                 max_positions=n, weight=1 / n)
            for n in (30, 100) for e in ('strict12', 'weekly_risk')
            for p in ('fixed20', 'pure_flight60') for b in (10, 20)]


def make_account(spec, calendar, actions=None):
    n = spec['max_positions']
    if n not in (10, 30, 100) or not math.isclose(spec['weight'], 1 / n, rel_tol=0, abs_tol=1e-15):
        raise ValueError('unregistered capacity/weight')
    if spec['bp'] not in (10, 20):
        raise ValueError('unregistered cost')
    return Strict12Account(calendar, spec['entry'], spec['policy'], actions=actions,
                           initial_capital=1_000_000., max_positions=n,
                           weight=spec['weight'], slippage=spec['bp'] / 10000)


def testing_family(previous, comparisons):
    if len(previous) != 18 or len(comparisons) != 16:
        raise ValueError('expected original 18 and new 16 tests')
    cols = ['cohort', 'policy', 'p_value']
    added = pd.DataFrame([dict(cohort='strict12_capacity', policy=r['comparison_id'],
                               p_value=r['p_value']) for r in comparisons])
    result = pd.concat([previous[cols], added], ignore_index=True)
    result['global_holm34'] = holm(result.p_value.tolist(), family_size=34)
    return result
