import importlib

import numpy as np
import pandas as pd
import pytest


def module():
    try:
        return importlib.import_module('core.strategy_three.b2_image')
    except ModuleNotFoundError:
        pytest.fail('image B2 observations and conditions not implemented')


def observation():
    return pd.DataFrame([dict(close=10.4, high=10.6, pre_close=10., volume_shares=130., previous_volume=100.,
        j_value=55., previous_j=12., bear_bull_volume50=.9, max_volume35=200., max_nonbull_volume35=199.,
        continuous_close=10.4, white_line=10., yellow_line=9.8, full_volume50=True,
        is_entry_eligible=True, is_tradable=True, research_eligible=True, is_st_approx=False)])


def bars(n=70):
    d = pd.bdate_range('2020-01-01', periods=n)
    f = pd.DataFrame(dict(ts_code='600000.SH', trade_date=d.date, open=10., high=10.5, low=9.5, close=10.1,
        pre_close=10., continuous_open=10., continuous_high=10.5, continuous_low=9.5, continuous_close=10.1,
        volume_shares=100., white_line=9.9, yellow_line=9.8,
        is_entry_eligible=True, is_tradable=True, research_eligible=True, is_st_approx=False))
    return f


def test_exact_user_boundaries_and_no_b1_or_financial_requirement():
    o = observation().assign(strict12_proxy=False, c12_risk=False)
    result = module().image_conditions(o)
    assert result.hit.all()
    for name, value in [('j_value', 55.01), ('previous_j', 12.01), ('volume_shares', 129.9),
                        ('high', 10.601), ('bear_bull_volume50', .901), ('close', 10.399)]:
        f = o.copy(); f[name] = value
        assert not module().image_conditions(f).hit.any(), name


def test_upper_percentage_is_high_minus_close_over_preclose_not_range_or_body():
    o = observation().assign(open=10.5, high=10.6)
    assert module().image_conditions(o).hit.all()
    # Even if the candle opens above close, the user's high-close definition
    # must not silently become high-max(open,close).
    o['high'] = 10.7
    assert not module().image_conditions(o).hit.any()


def test_max_volume_tie_with_nonbull_and_missing_history_fail():
    for k, v in [('max_nonbull_volume35', 200.), ('full_volume50', False), ('previous_volume', 0.),
                 ('bear_bull_volume50', np.nan), ('is_st_approx', True)]:
        o = observation(); o[k] = v
        assert not module().image_conditions(o).hit.any()


def test_volume_windows_include_today_and_doji_counts_neither_side():
    f = bars()
    f.loc[20:39, 'close'] = 9.9
    f.loc[40:44, 'close'] = f.loc[40:44, 'open']
    for c in ('open', 'close', 'high', 'low'):
        f['continuous_' + c] = f[c]
    obs = module().image_observations(f)
    # Last 50 rows: 20 bearish, 5 doji, 25 bullish.
    assert obs.iloc[-1].bear_bull_volume50 == pytest.approx(.8)
    assert obs.iloc[-1].max_volume35 == 100. and obs.iloc[-1].max_nonbull_volume35 == 100.
    f.loc[69, 'volume_shares'] = 200.
    obs = module().image_observations(f)
    assert obs.iloc[-1].bear_bull_volume50 == pytest.approx(2000 / 2600)
    assert obs.iloc[-1].max_volume35 == 200. and obs.iloc[-1].max_nonbull_volume35 == 100.


def test_full_warmup_preserves_first_previous_j_and_prefix_causality():
    f = bars()
    full = module().image_observations(f)
    split = module().image_observations(f.iloc[55:], history=f.iloc[:55])
    pd.testing.assert_frame_equal(full.iloc[55:].reset_index(drop=True), split)
    assert split.iloc[0].previous_j == pytest.approx(full.iloc[54].j_value)
    prefix = module().image_observations(f.iloc[:60])
    pd.testing.assert_frame_equal(full.iloc[:60].reset_index(drop=True), prefix)


def test_outcome_labels_and_unordered_history_are_rejected():
    f = bars()
    with pytest.raises(ValueError, match='label'):
        module().image_observations(f.assign(return_20=.5))
    with pytest.raises(ValueError, match='history'):
        module().image_observations(f.iloc[55:], history=f.iloc[:56])


def test_independent_funnel_accepts_readonly_pandas_arrays():
    from runpy import run_path
    from pathlib import Path
    p = Path(__file__).resolve().parents[2] / 'research/backtests/2026-10-25-strategy-three-b1/verify_b2_image_inputs.py'
    ns = run_path(str(p))
    assert 'independent_funnel' in ns, 'readonly-safe independent funnel missing'
    original = np.array([True, True, False]); original.setflags(write=False)
    result = ns['independent_funnel'](original, {'a': np.array([True, False, True]), 'b': np.array([True, True, True])})
    assert result == {'a': 1, 'b': 1} and original.tolist() == [True, True, False]
