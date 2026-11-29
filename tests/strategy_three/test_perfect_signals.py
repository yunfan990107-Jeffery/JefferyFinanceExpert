import importlib

import duckdb
import numpy as np
import pandas as pd
import pytest


def module():
    try:
        return importlib.import_module('core.strategy_three.perfect_signals')
    except ModuleNotFoundError:
        pytest.fail('perfect B1 causal signals not implemented')


def sample(n=150):
    close = np.linspace(8., 10.1, n)
    frame = pd.DataFrame(dict(ts_code='600000.SH',
        trade_date=pd.bdate_range('2020-01-01', periods=n).date,
        open=close - .02, high=close + .02, low=close - .04, close=close,
        pre_close=np.r_[close[0], close[:-1]], continuous_open=close - .02,
        continuous_high=close + .02, continuous_low=close - .04,
        continuous_close=close, white_line=close - .05, yellow_line=close - .2,
        j_value=15., volume_shares=1000., up_limit=close * 1.1,
        research_eligible=True, is_tradable=True, is_st_approx=False, risk_proxy=True))
    frame.loc[n - 10, ['high', 'continuous_high']] = close[-1] * 1.12
    frame.loc[n - 1, 'volume_shares'] = 500.
    return frame


def test_twelve_all_required_no_old_spike_rule():
    frame = sample()
    out = module().build_signals(frame, frame.iloc[:0])
    assert out.iloc[-1].strict12_proxy
    assert len(module().CONDITIONS) == 12
    assert out.iloc[-1][list(module().CONDITIONS)].all()
    assert frame.volume_shares.max() / frame.volume_shares.mean() < 2.4
    bad = frame.copy()
    bad.loc[len(bad) - 1, 'risk_proxy'] = False
    assert not module().build_signals(bad, bad.iloc[:0]).iloc[-1].strict12_proxy


def test_ohlc_and_volume_boundaries_and_flat_candle():
    frame = sample()
    i = len(frame) - 1
    frame.loc[i, ['close', 'continuous_close']] = 10.18
    frame.loc[i, ['open', 'continuous_open']] = 10.16
    frame.loc[i, ['high', 'continuous_high']] = 10.21
    frame.loc[i, ['low', 'continuous_low']] = 9.81
    frame.loc[i, 'pre_close'] = 10.
    frame.loc[i, 'volume_shares'] = 800.
    out = module().build_signals(frame, frame.iloc[:0]).iloc[-1]
    assert out.c04_return and out.c05_range and out.c07_upper and out.c08_dry
    # Exactly .8 does not pass the ratio arm; minimum-volume arm does.
    frame.loc[i - 1, 'volume_shares'] = 700.
    frame.loc[i, ['open', 'continuous_open']] = 10.18
    out = module().build_signals(frame, frame.iloc[:0]).iloc[-1]
    assert not out.c06_bull and not out.c08_dry


def test_structure_break_and_future_prefix_invariance():
    frame = sample(180)
    short = module().build_signals(frame.iloc[:150], frame.iloc[:0])
    full = module().build_signals(frame, frame.iloc[:0])
    pd.testing.assert_frame_equal(short, full.iloc[:150].reset_index(drop=True))
    broken = sample()
    broken.loc[len(broken) - 1, ['low', 'continuous_low']] = 1.
    assert not module().build_signals(broken, broken.iloc[:0]).iloc[-1].strict12_proxy


def test_full_history_warmup_matches_unsplit_and_rejects_future_history():
    frame = sample(240)
    full = module().build_signals(frame, frame.iloc[:0])
    split = module().build_signals(frame.iloc[100:].reset_index(drop=True), frame.iloc[:100])
    pd.testing.assert_frame_equal(split, full.iloc[100:].reset_index(drop=True))
    with pytest.raises(ValueError):
        module().build_signals(frame.iloc[100:], frame.iloc[:101])


def test_financial_announcement_same_day_invisible_and_missing_not_pass():
    days = pd.bdate_range('2020-01-06', periods=3).date
    bars = pd.DataFrame(dict(ts_code=['a', 'a', 'b'], trade_date=days))
    facts = pd.DataFrame([dict(ts_code='a', ann_date=days[0], end_date=pd.Timestamp('2019-12-31').date(),
        update_flag='0', q_roe=2., debt_to_assets=50.)])
    con = duckdb.connect()
    con.register('bars', bars)
    con.register('raw_fina_indicator', facts)
    out = module().risk_context(con)
    con.close()
    assert out.risk_proxy.tolist() == [False, True, False]


@pytest.mark.parametrize('kind', range(1, 5))
def test_shapes_are_causal_and_can_be_identified(kind):
    frame = sample()
    i, peak, start = 149, 140, 115
    frame.loc[start, ['low', 'continuous_low']] = 9.
    frame.loc[start, 'yellow_line'] = 9.
    frame.loc[start:peak, 'volume_shares'] = 3000.
    frame.loc[peak + 1:, 'volume_shares'] = 500.
    if kind == 2:
        frame.loc[125, ['open', 'continuous_open']] = 11.
        frame.loc[125, 'pre_close'] = 11.
        frame.loc[125, 'volume_shares'] = 20_000.
    elif kind == 3:
        frame.loc[125, ['open', 'continuous_open', 'pre_close']] = 9.
        frame.loc[125, 'volume_shares'] = 20_000.
        frame.loc[130:149, ['high', 'continuous_high']] = 10.2
    elif kind == 4:
        frame.loc[140, 'up_limit'] = frame.loc[140, 'close']
        frame.loc[140, 'volume_shares'] = 2000.
    result = module().classify_shapes(module().observables(frame), i, peak, start)
    assert result[kind - 1]
    future = pd.concat([frame, sample(20).assign(trade_date=pd.bdate_range('2021-01-01', periods=20).date)])
    assert module().classify_shapes(module().observables(future.reset_index(drop=True)), i, peak, start) == result


def test_independent_signal_verifier_catches_changed_condition():
    try:
        audit = importlib.import_module('core.strategy_three.perfect_audit')
    except ModuleNotFoundError:
        pytest.fail('independent perfect-B1 verifier not implemented')
    frame = sample()
    actual = module().build_signals(frame, frame.iloc[:0])
    audit.verify_signal_stock(frame, frame.iloc[:0], actual)
    actual.loc[len(actual) - 1, 'strict12_proxy'] = False
    with pytest.raises(AssertionError):
        audit.verify_signal_stock(frame, frame.iloc[:0], actual)


def test_recovery_serializes_numpy_gates_and_keeps_zero_cohort(tmp_path):
    try:
        recovery = importlib.import_module('core.strategy_three.perfect_recovery')
    except ModuleNotFoundError:
        pytest.fail('summary-only perfect B1 recovery not implemented')
    import json
    assert json.loads(recovery.encode_checks({'holm': np.float64(.2) < .05})) == {'holm': False}
    columns = ['cohort', 'policy', 'status', 'signal_date', 'return_10', 'return_20',
        'mark_return_10', 'ca_approx', 'holding_anomaly', 'unmodeled_action', 'holding_days']
    events = pd.DataFrame(columns=columns)
    summary = recovery.analyze(events, list(pd.bdate_range('2020-01-01', periods=80).date), tmp_path)
    assert len(summary) == 18
    assert summary.closed_trades.eq(0).all()
    assert not summary.candidate_pass.any()
    assert len(summary.loc[summary.cohort.eq('perfect4')]) == 2
