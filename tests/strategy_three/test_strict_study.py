import numpy as np
import pandas as pd
import pytest


def prepared_bars():
    from tests.quant.factors.conftest import random_walk_bars
    from core.quant.factors import compute_factor_by_ref
    from core.quant.factors.common import _compute_dual_line
    bars = random_walk_bars(42, 600)
    initial = compute_factor_by_ref('zg.b1.v1', bars)
    price_setup = initial.white_above_yellow.fillna(False) & initial.close_above_yellow.fillna(False) & initial.j_below_16.fillna(False)
    spike = int(np.flatnonzero(price_setup & (np.arange(len(bars)) >= 180))[0])
    bars.loc[spike, 'volume_shares'] = bars.volume_shares.iloc[spike-30:spike].mean()*20
    lines = _compute_dual_line(bars, {'white_span': 10, 'yellow_mas': [14, 28, 57, 114]})
    bars['white_line'], bars['yellow_line'] = lines.white_line, lines.yellow_line
    factor = compute_factor_by_ref('zg.b1.v1', bars)
    bars['j_value'] = factor.j_value
    bars['research_eligible'] = np.arange(len(bars)) >= 113
    return bars, factor


def test_strict_four_matches_registered_factor_with_and_without_prehistory():
    from core.strategy_three.strict_study import strict_four
    bars, factor = prepared_bars()
    expected = factor.strict_hit_4_of_4.fillna(False).astype(bool) & bars.research_eligible
    assert expected.any()
    full = strict_four(bars, bars.iloc[:0])
    np.testing.assert_array_equal(full.strict_four, expected)
    short = strict_four(bars.iloc[180:].reset_index(drop=True), bars.iloc[:180])
    pd.testing.assert_frame_equal(short, full.iloc[180:].reset_index(drop=True))
    crossing = strict_four(bars.iloc[208:].reset_index(drop=True), bars.iloc[:208])
    pd.testing.assert_frame_equal(crossing, full.iloc[208:].reset_index(drop=True))


def test_future_cannot_change_signal_and_no_extra_candle_or_s1_gate():
    from core.strategy_three.strict_study import strict_four
    bars, _ = prepared_bars()
    original = strict_four(bars.iloc[:400], bars.iloc[:0])
    changed = bars.copy()
    changed.loc[400:, 'volume_shares'] = 1.e15
    pd.testing.assert_frame_equal(original, strict_four(changed, bars.iloc[:0]).iloc[:400])
    # Strict-four must not silently include the later small-bull/contract/S1 filters.
    changed['open'] = changed.close*1.05
    changed['s1_signal'] = True
    pd.testing.assert_frame_equal(original, strict_four(changed.iloc[:400], changed.iloc[:0]))


def test_four_thresholds_are_all_required_and_entry_eligibility_is_preserved():
    from core.strategy_three.strict_study import strict_four
    bars, _ = prepared_bars()
    history = bars.iloc[:180].copy()
    history['volume_shares'] = 100.
    current = bars.iloc[180:181].copy().reset_index(drop=True)
    current.loc[0, ['white_line', 'yellow_line', 'continuous_close', 'j_value', 'volume_shares']] = [11., 10., 10.5, 15.9, 1000.]
    assert strict_four(current, history).strict_four.iloc[0]
    for column, value in [('white_line', 10.), ('j_value', 16.), ('continuous_close', 10.), ('volume_shares', 100.)]:
        bad = current.copy(); bad.loc[0, column] = value
        assert not strict_four(bad, history).strict_four.iloc[0], column
    current['research_eligible'] = False
    assert not strict_four(current, history).strict_four.iloc[0]


def test_duplicate_cross_stock_and_future_history_are_rejected():
    from core.strategy_three.strict_study import strict_four
    bars, _ = prepared_bars()
    with pytest.raises(ValueError, match='stock|unique|date'):
        strict_four(pd.concat([bars, bars.iloc[:1]]), bars.iloc[:0])
    with pytest.raises(ValueError, match='history'):
        strict_four(bars.iloc[180:], bars.iloc[:181])
    wrong = bars.iloc[:180].copy(); wrong['ts_code'] = '000001.SZ'
    with pytest.raises(ValueError, match='stock'):
        strict_four(bars.iloc[180:], wrong)


def test_only_two_fixed_policies_no_reversal_wave_or_exit_search():
    from core.strategy_three.strict_study import policy_specs
    assert policy_specs() == [
        dict(id='strict_four_h10', entry_field='strict_four', horizon=10, exit_mode='fixed'),
        dict(id='strict_four_h20', entry_field='strict_four', horizon=20, exit_mode='fixed'),
    ]
