from datetime import date, timedelta

import pandas as pd
import pytest


def bars():
    days = pd.bdate_range('2026-01-02', periods=90)
    rows = []
    for i, day in enumerate(days):
        close = 10 + (i % 12) * .08
        if i == 87:
            close = 10.9
        rows.append(dict(ts_code='600000.SH', trade_date=day.date(), open=close-.03,
            high=close+.1, low=close-.1, close=close, pre_close=close-.02,
            continuous_open=close-.03, continuous_high=close+.1, continuous_low=close-.1,
            continuous_close=close, volume_shares=500000 if i == 87 else 100000,
            amount_yuan=1000000, adj_factor=1., up_limit=12., down_limit=8., limit_status=0,
            is_suspended=False, is_st_approx=False, is_tradable=True, is_entry_eligible=True))
    return pd.DataFrame(rows)


def test_declarative_signal_uses_only_data_through_requested_day(tmp_path):
    from core.strategy_platform.plugins import DeclarativePlugin
    from core.strategy_platform.registry import StrategyRegistry
    definition = StrategyRegistry(tmp_path).get('double-five-template')
    plugin = DeclarativePlugin(definition)
    frame = bars()
    day = frame.trade_date.iloc[-3]
    before = plugin.signals(frame, day)
    frame.loc[frame.trade_date.gt(day), 'continuous_close'] = 999999
    pd.testing.assert_frame_equal(before, plugin.signals(frame, day))
    assert not before.empty


def test_candidates_are_eligible_and_stably_ranked(tmp_path):
    from core.strategy_platform.plugins import candidate_rows
    frame = pd.DataFrame([
        dict(ts_code='600002.SH', trade_date=date(2026, 1, 2), entry_hit=True, rank_score=.5),
        dict(ts_code='600001.SH', trade_date=date(2026, 1, 2), entry_hit=True, rank_score=.5),
        dict(ts_code='600003.SH', trade_date=date(2026, 1, 2), entry_hit=False, rank_score=.9)])
    quotes = pd.DataFrame([dict(ts_code=code, close=10., pre_close=9.9, is_entry_eligible=True,
                               is_tradable=True) for code in frame.ts_code])
    result = candidate_rows(frame, quotes)
    assert [x['ts_code'] for x in result] == ['600001.SH', '600002.SH']
    assert [x['rank'] for x in result] == [1, 2]
    quotes.loc[quotes.ts_code.eq('600001.SH'), 'is_entry_eligible'] = False
    assert [x['ts_code'] for x in candidate_rows(frame, quotes)] == ['600002.SH']


def test_declarative_backtest_runs_real_engine_next_open(tmp_path):
    from core.strategy_platform.plugins import DeclarativePlugin
    from core.strategy_platform.registry import StrategyRegistry
    plugin = DeclarativePlugin(StrategyRegistry(tmp_path).get('double-five-template'))
    frame = bars()
    report = plugin.backtest_frames(frame, pd.DataFrame(), frame.trade_date.iloc[60], frame.trade_date.iloc[-1])
    assert report['orders']
    signals = {x['order_id']: x['signal_date'] for x in report['orders']}
    assert report['trades']
    assert all(x['trade_date'] > signals[x['order_id']] for x in report['trades'])
    assert min(x['cash'] for x in report['equity_curve']) >= 0
    assert report['environment']['cost_model']['slippage_rate'] == .002


def test_frozen_adapter_matches_direct_frozen_rank_and_preserves_no_entry(tmp_path):
    from core.strategy_platform.plugins import StrategyOnePlugin
    from core.strategy_platform.registry import StrategyRegistry
    from core.quant.research.strategy_one_d19 import apply_market_variant
    from core.quant.research.strategy_one_d21 import apply_ranking_variant, build_rank_state
    frame = bars()
    day = frame.trade_date.iloc[-1]
    candidates = pd.DataFrame([dict(ts_code='600000.SH', trade_date=day, raw_hit=True,
        cash_hit=True, breadth_rebound_hit=True, technical_score=70., advancer_ratio=.5,
        above_ma60_ratio=.2)])
    expected = apply_ranking_variant(apply_market_variant(candidates, 'union_low_mid_5slot'),
                                    build_rank_state(frame, candidates[['ts_code','trade_date']]), 'ma_depth_20')
    plugin = StrategyOnePlugin(StrategyRegistry(tmp_path).get('strategy-one-d23'))
    pd.testing.assert_frame_equal(plugin.rank_candidates(candidates, frame), expected)
    candidates['breadth_rebound_hit'] = False
    assert not plugin.rank_candidates(candidates, frame).entry_hit.any()


def test_readiness_does_not_treat_partial_data_as_no_signals():
    from core.strategy_platform.data import validate_sessions
    class Repo:
        def load_trade_dates(self, start, end): return [date(2026,1,5), date(2026,1,6)]
        def completed_partition_dates(self, start, end): return {date(2026,1,5)}
        def completed_endpoint_dates(self, endpoint, start, end): return {date(2026,1,5)}
    with pytest.raises(ValueError, match='完整'):
        validate_sessions(Repo(), date(2026,1,5), date(2026,1,6))


def test_frozen_account_adapter_matches_existing_provider(tmp_path):
    from core.strategy_platform.plugins import StrategyOnePlugin
    from core.strategy_platform.registry import StrategyRegistry
    from core.quant.research.strategy_one_paper import replay
    from tests.quant.research.test_strategy_one_paper import inputs
    dates,frame,ranked=inputs()
    ranked['strong_only_day']=False
    registry=StrategyRegistry(tmp_path)
    for key,mode in [('strategy-one-d23','D23'),('strategy-one-ma','MA5_20')]:
        expected=replay(mode,frame,ranked,set(),pd.DataFrame(),20)
        actual=StrategyOnePlugin(registry.get(key)).backtest_frames(frame,pd.DataFrame(),dates[0],dates[-1],ranked=ranked)
        assert actual['equity_curve'][-1]['nav'] == pytest.approx(expected[dates[-1]]['nav'])
        assert len(actual['trades']) == sum(len(row['fills']) for row in expected.values())


def test_daily_snapshot_compacts_charts_without_changing_full_history():
    from core.strategy_platform.data import decision_history
    frame=bars()
    original=frame.copy(deep=True)
    day=frame.trade_date.iloc[-1]
    ranked=pd.DataFrame([dict(ts_code='600000.SH',trade_date=day,entry_hit=False)])
    compact=decision_history(frame,ranked,day)
    assert len(compact)==1
    ranked['entry_hit']=True
    assert len(decision_history(frame,ranked,day))==len(frame)
    pd.testing.assert_frame_equal(frame,original)
