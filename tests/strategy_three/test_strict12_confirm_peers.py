from datetime import date
import importlib

import numpy as np
import pandas as pd
import pytest


def module():
    try:
        return importlib.import_module('core.strategy_three.strict12_confirm_peers')
    except ModuleNotFoundError:
        pytest.fail('confirmation peer adapter not implemented')


def universe():
    return pd.DataFrame(dict(ts_code=[f'{i:06}.SH' for i in range(20)], trade_date=date(2020, 1, 6),
        industry='i', is_entry_eligible=True, is_tradable=True, research_eligible=True,
        is_st_approx=False, c12_risk=True, strict12_proxy=True, cash_hit=False,
        trend20=np.arange(20), vol20=np.arange(20), liquidity20=np.arange(20)))


def requests():
    return pd.DataFrame([dict(cohort='recovery', ts_code='000010.SH', signal_date=date(2020, 1, 6)),
        dict(cohort='recovery', ts_code='000009.SH', signal_date=date(2020, 1, 6))])


def test_exclude_all_same_branch_confirmations_but_not_ordinary_preparations():
    result = module().match_confirmations(universe(), requests())
    r = result.loc[result.ts_code.eq('000010.SH')].iloc[0]
    assert r.matched and r['group'] == 'confirmation'
    assert '000009.SH' not in [r[f'control_{i}'] for i in range(3)]
    assert r.control_0 == '000011.SH'


def test_branch_specific_exclusion_and_determinism():
    tasks = pd.concat([requests(), requests().iloc[:1].assign(cohort='b2_proxy')], ignore_index=True)
    a = module().match_confirmations(universe(), tasks)
    b = module().match_confirmations(universe().sample(frac=1, random_state=4), tasks.sample(frac=1, random_state=3))
    pd.testing.assert_frame_equal(a, b)
    r = a.loc[a.cohort.eq('b2_proxy')].iloc[0]
    assert '000009.SH' in [r[f'control_{i}'] for i in range(3)]


def test_risk_research_and_st_eligibility_not_old_cash_flags():
    for key, value in [('c12_risk', False), ('research_eligible', False), ('is_st_approx', True)]:
        pool = universe()
        pool.loc[pool.ts_code.ne('000010.SH'), key] = value
        assert not module().match_confirmations(pool, requests().iloc[:1]).iloc[0].matched


def test_labels_duplicate_tasks_and_unknown_modes_are_rejected():
    with pytest.raises(ValueError, match='label'):
        module().match_confirmations(universe().assign(return_10=.5), requests())
    with pytest.raises(ValueError, match='duplicate'):
        module().match_confirmations(universe(), pd.concat([requests(), requests()]))
    with pytest.raises(ValueError, match='mode'):
        module().match_confirmations(universe(), requests().assign(cohort='strict12_proxy'))


def test_pairing_requires_all_controls_and_actual_cost_separation():
    m = module()
    targets = pd.DataFrame([dict(entry_mode='recovery', bp=10, ts_code='t', signal_date=date(2020, 1, 6),
        status='closed', return_10=.1, mark_return_10=np.nan)])
    links = pd.DataFrame([dict(cohort='recovery', ts_code='t', trade_date=date(2020, 1, 6),
        matched=True, control_0='a', control_1='b', control_2='c')])
    controls = pd.DataFrame([dict(ts_code=c, bp=10, signal_date=date(2020, 1, 6), status='closed',
        return_10=v, mark_return_10=np.nan) for c, v in [('a', .01), ('b', .02), ('c', .03)]])
    controls = pd.concat([controls, controls.assign(bp=20, return_10=-.5)], ignore_index=True)
    result = m.pair_confirmation_events(targets, links, controls).iloc[0]
    assert result.peer_mean == pytest.approx(.02) and result.increment == pytest.approx(.08)
    with pytest.raises(ValueError, match='missing'):
        m.pair_confirmation_events(targets, links, controls.loc[controls.ts_code.ne('c')])


def test_family_carries_exact_prior_42_p_values():
    old = pd.DataFrame(dict(cohort='old', policy=[str(i) for i in range(42)], p_value=np.linspace(.001, 1, 42)))
    new = [dict(comparison_id=f'{m}_{bp}', p_value=.1) for m in ('recovery', 'b2_proxy') for bp in (10, 20)]
    result = module().testing_family(old, new)
    pd.testing.assert_frame_equal(result.iloc[:42][list(old)].reset_index(drop=True), old)
    assert len(result) == 46 and 'global_holm46' in result


def test_analysis_handles_date_index_without_series_ne_and_preserves_absolute_gate():
    try:
        m = importlib.import_module('core.strategy_three.strict12_confirm_peer_analysis')
    except ModuleNotFoundError:
        pytest.fail('metadata-only peer analysis repair not implemented')
    rows = []
    for mode in ('recovery', 'b2_proxy'):
        for bp in (10, 20):
            for day in (date(2020, 1, 6), date(2024, 1, 8)):
                rows.append(dict(entry_mode=mode, bp=bp, signal_date=day, matched=True, target_point=.1,
                    peer_mean=.02, increment=.08, clean_pair=True, status='closed', worst_increment=.08,
                    **{f'c{i}_peer_open': False for i in range(3)}))
    previous = pd.DataFrame(dict(cohort='old', policy=[str(i) for i in range(42)], p_value=1.))
    table, annual, comparisons, family = m.analyze_pairs(pd.DataFrame(rows), [date(2020, 1, 6), date(2024, 1, 8)],
        previous, {'recovery': False, 'b2_proxy': False})
    assert len(table) == len(comparisons) == 4 and len(annual) == 44 and len(family) == 46
    assert all(r['worst_leave_one_year_daily'] == pytest.approx(.08) for r in table)
    assert not any(r['candidate_pass'] for r in table)
