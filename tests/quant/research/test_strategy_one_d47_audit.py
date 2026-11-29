"""Final research audit must distinguish cash-only signals from inherited holdings."""
import importlib
import json
from datetime import date
from dataclasses import asdict
import pandas as pd
import pytest


def module():
    return importlib.import_module('core.quant.research.strategy_one_d47_audit')


def test_market_gate_boundaries_and_lag_do_not_use_future_observations():
    m = module()
    days = list(pd.bdate_range('2026-01-01', periods=9).date)
    market = pd.DataFrame(dict(trade_date=days, above_ma20_ratio=[.1]*5+[.2]*4,
        above_ma60_ratio=[m.MA60_LOW]*9, advancer_ratio=[0.]*9))
    gate = m.independent_market_gate(market)
    assert not gate.iloc[4].entry_market_day and gate.iloc[5].entry_market_day
    changed = market.copy(); changed.loc[7:, 'above_ma20_ratio'] = .001
    pd.testing.assert_frame_equal(gate.iloc[:7], m.independent_market_gate(changed).iloc[:7])
    market.loc[5, 'above_ma60_ratio'] = m.MA60_MID
    market.loc[5, 'advancer_ratio'] = m.ADVANCER
    assert m.independent_market_gate(market).iloc[5].strong_only_day


def test_duplicate_market_dates_fail_closed():
    m = module()
    with pytest.raises(ValueError, match='duplicate'):
        m.independent_market_gate(pd.DataFrame(dict(trade_date=[date(2026,1,1)]*2,
            above_ma20_ratio=.1, above_ma60_ratio=.1, advancer_ratio=.1)))


def test_no_new_entry_does_not_mean_no_inherited_position():
    m = module()
    fills = pd.DataFrame([dict(side='buy', trade_date='2026-08-27'), dict(side='sell', trade_date='2026-08-28')])
    summary = m.continuation_summary(fills, cutoff='2026-08-27', cutoff_equity=100., ending_equity=98.,
        inherited_positions=2, ending_positions=1)
    assert summary['new_buy_fills'] == 0 and summary['sell_fills'] == 1
    assert not summary['flat_entire_period'] and summary['ending_positions'] == 1
    assert summary['period_return'] == pytest.approx(-.02)
    assert summary['genuine_prospective_performance'] is False


def test_source_manifest_drift_cannot_be_certified(tmp_path):
    m = module()
    (tmp_path/'data.csv').write_text('original', encoding='utf-8')
    digest = m.sha256(tmp_path/'data.csv')
    (tmp_path/'manifest.json').write_text(json.dumps(dict(status='complete', output_hashes={'data.csv':digest})), encoding='utf-8')
    assert m.verify_manifest(tmp_path)['output_hashes'] == 1
    (tmp_path/'data.csv').write_text('changed', encoding='utf-8')
    with pytest.raises(ValueError, match='drift'):
        m.verify_manifest(tmp_path)


def test_future_followup_requires_new_calendar_and_no_backfilled_predictions():
    m = module()
    plan = m.followup_config(date(2026,10,17), date(2026,9,29), date(2026,9,29), [])
    assert plan['state'] == 'waiting_for_fresh_data_and_calendar'
    assert plan['first_future_session'] is None
    assert plan['predictions_created'] == 0 and plan['challengers'] == []
    assert not plan['ready_for_live_signals']
    ready = m.followup_config(date(2026,10,17), date(2026,10,16), date(2026,12,31), [date(2026,10,19)])
    assert ready['first_future_session'] == '2026-10-19' and ready['ready_for_live_signals']
    with pytest.raises(ValueError, match='after freeze'):
        m.followup_config(date(2026,10,17), date(2026,10,16), date(2026,12,31), [date(2026,9,30)])


def test_real_continuation_carries_cutoff_holdings_and_naturally_executes_exit(tmp_path):
    m = module()
    from core.quant.research import strategy_one_d33_rank as r
    from core.quant.research.strategy_one_d23 import strategy_for_d23_variant
    from core.quant.engine.backtest import BacktestEngine
    from core.quant.engine.corporate_actions import CorporateActionBook
    days = list(pd.bdate_range('2021-01-04', periods=23).date)
    bars = pd.DataFrame(dict(ts_code='A', trade_date=days, open=100., high=101., low=99., close=100.,
        continuous_close=100., volume_shares=1e6, up_limit=1000., down_limit=1.,
        is_suspended=False, is_tradable=True, is_entry_eligible=True, is_st_approx=False))
    spec = strategy_for_d23_variant('recent_cohort_any_loss_cap5')
    ranked = pd.DataFrame(dict(ts_code=['A'], trade_date=[days[0]], entry_hit=[True], rank_score=[1.]))
    frame = ranked.rename(columns={'entry_hit':r.HIT_COLUMN, 'rank_score':r.SCORE_COLUMN})
    costs = r.CostModel.load_defaults(); old = bars.iloc[:21]
    raw = r._SignalExecutor(spec, frame, r._StrategyOneExitRules(spec, frame, old, params=r.FIXED_EXIT_PARAMS), costs)
    provider = r.RecentCohortPositionCap(r.RegimePositionCap(raw, set()), rule='any_loss')
    r._reset_order_counter(); result = BacktestEngine(old, 1e6, costs).run(provider)
    reference = tmp_path/'reference'; reference.mkdir()
    result.equity_curve.to_csv(reference/'equity.csv', index=False)
    pd.DataFrame([asdict(f) for f in result.fills]).to_csv(reference/'fills.csv', index=False)
    prepared = (spec, old, ranked, None, set(), CorporateActionBook(), None, days[:21], {})
    summary = m.run_continuation(prepared, bars, CorporateActionBook(), days[20],
        tmp_path/'continuous', reference)
    assert summary['inherited_positions'] == 1
    assert summary['new_buy_fills'] == 0 and summary['sell_fills'] == 1
    assert summary['ending_positions'] == 0 and not summary['flat_entire_period']
    sold = pd.read_csv(tmp_path/'continuous/fills.csv').iloc[-1]
    assert sold.trade_date == str(days[21]) and sold.reason == 'max_holding'


def test_forward_overlap_is_checked_against_original_cache_not_only_two_copies(tmp_path):
    m = module()
    rows = pd.DataFrame(dict(ts_code=['A'], trade_date=[date(2026,7,30)], raw_hit=[True],
        technical_score=[.5], factor_score=[.8], cash_hit=[True], above_ma20_ratio=[.2],
        above_ma20_ratio_lag5=[.1], above_ma60_ratio=[.2], low_breadth_hit=[True], breadth_rebound_hit=[True]))
    original = tmp_path/'original.parquet'; rows.to_parquet(original, index=False)
    frozen = tmp_path/'source.json'; frozen.write_text(json.dumps(dict(inputs=dict(
        candidate_cache=str(original), candidate_cache_sha256=m.sha256(original)))), encoding='utf-8')
    rows.to_parquet(tmp_path/'overlap-frozen.parquet', index=False)
    rows.to_parquet(tmp_path/'overlap-fresh.parquet', index=False)
    audit = dict(frozen_manifest_sha256=m.sha256(frozen), frozen_candidate_sha256=m.sha256(original), overlap_parity_rows=1)
    (tmp_path/'audit.json').write_text(json.dumps(audit), encoding='utf-8')
    assert m.verify_forward_inputs(tmp_path, frozen, ['A'])['overlap_rows'] == 1
    changed = rows.copy(); changed['factor_score'] = .9
    changed.to_parquet(tmp_path/'overlap-frozen.parquet', index=False)
    changed.to_parquet(tmp_path/'overlap-fresh.parquet', index=False)
    with pytest.raises(AssertionError):
        m.verify_forward_inputs(tmp_path, frozen, ['A'])


def test_final_archive_requires_requirement_audit_not_just_green_tests(tmp_path):
    m = module()
    with pytest.raises(ValueError, match='scope audit'):
        m.seal_archive(tmp_path)
