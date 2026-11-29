import importlib
import json
from datetime import date

import numpy as np
import pandas as pd
import pytest


def module():
    try:
        return importlib.import_module('core.strategy_three.strict12_baseline')
    except ModuleNotFoundError:
        pytest.fail('fixed twelve-condition baseline guards not implemented')


def universe():
    return pd.DataFrame(dict(ts_code=[f'{i:06}.SH' for i in range(20)],
        trade_date=date(2020, 1, 6), industry='i', is_entry_eligible=True,
        is_tradable=True, c12_risk=True, strict12_proxy=[i == 10 for i in range(20)],
        trend20=np.arange(20), vol20=np.arange(20), liquidity20=np.arange(20)))


def tasks():
    return pd.DataFrame([dict(cohort='strict12_proxy', ts_code='000010.SH', signal_date=date(2020, 1, 6))])


def test_actual_baseline_identity_is_frozen_and_not_production():
    m = module().verify_baseline()
    assert m['baseline_id'] == 'strategy03.strict12.v1'
    assert m['signal_field'] == 'strict12_proxy' and m['entry_rules_frozen']
    assert not m['production_enabled']


def test_drift_is_rejected_without_rewriting_old_results(tmp_path):
    p = tmp_path / 'input.txt'
    p.write_text('old', encoding='utf-8')
    from core.strategy_two.inputs import sha256_file
    m = module().verify_baseline()
    m['identities'] = {'input.txt': sha256_file(p)}
    cfg = tmp_path / 'baseline.json'
    cfg.write_text(json.dumps(m), encoding='utf-8')
    assert module().verify_baseline(cfg, root=tmp_path)['signal_field'] == 'strict12_proxy'
    p.write_text('changed', encoding='utf-8')
    with pytest.raises(ValueError, match='drift'):
        module().verify_baseline(cfg, root=tmp_path)


def test_three_same_industry_style_peers_and_new_risk_alias():
    raw = universe()
    # Old cash-value flags must not accidentally constrain the new risk pool.
    raw['cash_hit'] = False
    raw['strict_four'] = True
    result = module().match_baseline(raw, tasks()).iloc[0]
    assert result.matched
    assert result['group'] == 'strict12_baseline'
    assert {result.control_0, result.control_1} == {'000009.SH', '000011.SH'}
    # The third distance is mathematically tied; binary rank fractions need
    # not be bitwise equal. Either neighbor is valid, but order must reproduce.
    assert result.control_2 in {'000008.SH', '000012.SH'}


def test_no_peer_completion_or_caliper_relaxation_when_pool_insufficient():
    raw = universe()
    raw.loc[raw.ts_code.ne('000010.SH'), 'c12_risk'] = False
    assert not module().match_baseline(raw, tasks()).iloc[0].matched
    raw = universe()
    raw.loc[raw.ts_code.ne('000010.SH'), 'industry'] = 'other'
    assert not module().match_baseline(raw, tasks()).iloc[0].matched


def test_future_labels_forbidden_and_matching_order_deterministic():
    raw = universe()
    pd.testing.assert_frame_equal(module().match_baseline(raw, tasks()),
                                  module().match_baseline(raw.sample(frac=1, random_state=2), tasks()))
    with pytest.raises(ValueError, match='label'):
        module().match_baseline(raw.assign(return_10=.2), tasks())
