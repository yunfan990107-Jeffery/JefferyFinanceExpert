"""Label-free, branch-specific peer matching and actual-cost event pairing."""
import numpy as np
import pandas as pd

from core.strategy_three.strict12_confirm_study import point
from core.strategy_three.tail_inputs import style_matches
from core.strategy_two.analysis import holm

MODES = ('recovery', 'b2_proxy')
TARGET_KEYS = ['entry_mode', 'bp', 'ts_code', 'signal_date']
CONTROL_KEYS = ['bp', 'ts_code', 'signal_date']
FLAGS = ['ca_approx', 'holding_anomaly', 'unmodeled_action']


def match_confirmations(universe, requests):
    for frame in (universe, requests):
        if any(str(c).startswith(('return_', 'mark_return_', 'future_', 'label_', 'outcome_')) for c in frame):
            raise ValueError('outcome label forbidden in confirmation matching')
    if requests.duplicated(['cohort', 'ts_code', 'signal_date']).any():
        raise ValueError('duplicate confirmation tasks')
    if not requests.cohort.isin(MODES).all():
        raise ValueError('unregistered confirmation mode')
    results = []
    eligible = (universe.c12_risk & universe.is_entry_eligible & universe.is_tradable
                & universe.research_eligible & ~universe.is_st_approx)
    for mode in MODES:
        tasks = requests.loc[requests.cohort.eq(mode)]
        if tasks.empty:
            continue
        excluded = pd.MultiIndex.from_frame(tasks.rename(columns={'signal_date': 'trade_date'})[['ts_code', 'trade_date']])
        hits = pd.MultiIndex.from_frame(universe[['ts_code', 'trade_date']]).isin(excluded)
        # These are semantic aliases for the frozen generic mechanism, not
        # claims that a confirmation is today's strict12 or a cash-value hit.
        view = universe.assign(cash_hit=eligible, strict_four=hits)
        results.append(style_matches(view, tasks))
    result = pd.concat(results, ignore_index=True).sort_values(['cohort', 'ts_code', 'trade_date']).reset_index(drop=True)
    result['group'] = 'confirmation'
    return result


def pair_confirmation_events(targets, links, controls):
    if targets.duplicated(TARGET_KEYS).any() or controls.duplicated(CONTROL_KEYS).any():
        raise ValueError('duplicate economic events')
    if links.duplicated(['cohort', 'ts_code', 'trade_date']).any():
        raise ValueError('duplicate links')
    match = links.rename(columns={'cohort': 'entry_mode', 'trade_date': 'signal_date'})
    work = targets.merge(match, on=['entry_mode', 'ts_code', 'signal_date'], how='left', validate='many_to_one')
    if work.matched.isna().any():
        raise ValueError('missing target matching record')
    work['target_point'] = point(work)
    work['target_dirty'] = work.reindex(columns=FLAGS, fill_value=False).fillna(False).any(axis=1)
    c = controls[CONTROL_KEYS].copy()
    c['peer_point'] = point(controls)
    c['peer_open'] = controls.status.str.startswith('open')
    c['peer_dirty'] = controls.reindex(columns=FLAGS, fill_value=False).fillna(False).any(axis=1)
    c['peer_worst'] = c.peer_point.where(~c.peer_open, -1.)
    for i in range(3):
        peer = c.rename(columns={'ts_code': f'control_{i}', **{k: f'c{i}_{k}' for k in c if k not in CONTROL_KEYS}})
        work = work.merge(peer, on=['bp', f'control_{i}', 'signal_date'], how='left', validate='many_to_one')
        if work.loc[work.matched, f'c{i}_peer_point'].isna().any():
            raise ValueError('missing matched economic control')
    for name in ('point', 'worst'):
        work[f'peer_{"mean" if name == "point" else name}'] = work[[f'c{i}_peer_{name}' for i in range(3)]].mean(axis=1, skipna=False).where(work.matched)
    work['increment'] = work.target_point - work.peer_mean
    work['worst_increment'] = work.target_point.where(~work.status.str.startswith('open'), -1.) - work.peer_worst
    work['clean_pair'] = (work.matched & ~work.target_dirty & ~work.status.str.startswith('open')
        & ~work[[f'c{i}_peer_dirty' for i in range(3)]].fillna(True).any(axis=1)
        & ~work[[f'c{i}_peer_open' for i in range(3)]].fillna(True).any(axis=1))
    return work


def testing_family(previous, comparisons):
    if len(previous) != 42 or len(comparisons) != 4:
        raise ValueError('expected prior42 and new4 tests')
    cols = ['cohort', 'policy', 'p_value']
    extra = pd.DataFrame([dict(cohort='strict12_confirm_peer', policy=c['comparison_id'], p_value=c['p_value']) for c in comparisons])
    result = pd.concat([previous[cols], extra], ignore_index=True)
    result['global_holm46'] = holm(result.p_value.tolist(), family_size=46)
    return result
