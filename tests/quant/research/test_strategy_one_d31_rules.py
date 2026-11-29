from datetime import date, timedelta
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from core.quant.contracts import OrderRequest, OrderSide
from core.quant.engine.portfolio import Portfolio, Position
from core.quant.research.strategy_one_d31_rules import (
    EpisodeState, ResearchExitRules, ConfirmAddExecutor,
    build_technical_state, rank_top_three, add_trigger,
)


def test_technical_state_does_not_change_when_future_is_appended():
    count = 180
    close = 100 + np.sin(np.arange(count) / 8) * 8 + np.arange(count) / 10
    bars = pd.DataFrame(dict(ts_code='A', trade_date=pd.bdate_range('2020-01-01', periods=count).date,
                             continuous_close=close, continuous_high=close+1,
                             continuous_low=close-1, volume_shares=np.arange(count)+100))
    before = build_technical_state(bars.iloc[:150])
    after = build_technical_state(bars).iloc[:150]
    pd.testing.assert_frame_equal(before, after)
    assert after.iloc[-1].prior_volume5 == pytest.approx(bars.volume_shares.iloc[144:149].mean())
    assert after.iloc[-1].prior_low10 == pytest.approx(bars.continuous_low.iloc[139:149].min())


def test_top3_is_ranked_before_outcomes_and_ties_are_deterministic():
    frame = pd.DataFrame(dict(ts_code=['D', 'C', 'B', 'A'], trade_date=[date(2020, 1, 2)]*4,
                              rank_score=[.5]*4, entry_hit=[True]*4))
    state = frame[['ts_code', 'trade_date']].assign(candle_quality=[.1,.2,.3,.4])
    baseline = rank_top_three(frame, state, 'baseline')
    assert baseline.loc[baseline.entry_hit, 'ts_code'].tolist() == ['A', 'B', 'C']
    changed = rank_top_three(frame, state, 'candle')
    assert changed.loc[changed.entry_hit, 'ts_code'].tolist() == ['A', 'B', 'C']
    reindexed = frame.set_axis([10,20,30,40])
    pd.testing.assert_frame_equal(rank_top_three(reindexed, state, 'candle'), changed)
    with pytest.raises(ValueError, match='duplicate'):
        rank_top_three(pd.concat([frame, frame.iloc[:1]]), state, 'baseline')


@pytest.mark.parametrize('variant,key', [('ma_cross', 'ma_cross'), ('macd_cross', 'macd_cross'), ('volume_breakout', 'volume_breakout')])
def test_add_trigger_requires_the_selected_confirmation(variant, key):
    row = dict(ma_cross=False, macd_cross=False, volume_breakout=False)
    assert not add_trigger(row, variant)
    row[key] = True
    assert add_trigger(row, variant)


def test_exit_clock_not_reset_by_add_and_trend_phase_is_latched():
    state = EpisodeState(date(2020, 1, 1), date(2020, 1, 2), 5)
    states = {'A': state}
    pos = Position(shares=100, cost_amount=1000, last_buy_date=date(2020, 1, 20))
    row = pd.Series(dict(close=10.5, continuous_close=10.5, ordinal=24,
                         ma5=10.4, ma20=10.2, below_ma5_2=False, below_ma20_2=False,
                         is_st_approx=False, atr14=.4, prior_low10=9))
    assert ResearchExitRules(states, 'hold20').should_exit('A', date(2020, 1, 29), pos, row) == 'max_holding'
    trend = ResearchExitRules(states, 'trend_switch')
    assert trend.should_exit('A', date(2020, 1, 29), pos, row) is None
    assert state.trend_confirmed
    row['ma5'] = 11
    row['ma20'] = 10.3
    row['below_ma5_2'] = True
    assert trend.should_exit('A', date(2020, 1, 30), pos, row) is None
    row['below_ma20_2'] = True
    assert trend.should_exit('A', date(2020, 1, 31), pos, row) == 'trend_ma20'


def test_atr_exit_allows_winner_past20_and_resets_for_new_episode():
    pos = Position(shares=100, cost_amount=1000)
    states = {'A': EpisodeState(date(2020, 1, 1), date(2020, 1, 2), 0, peak=14, trail_active=True)}
    rules = ResearchExitRules(states, 'atr_trail')
    row = pd.Series(dict(close=12, continuous_close=12, ordinal=25, ma5=11, ma20=10,
                         atr14=1, is_st_approx=False, below_ma5_2=False, below_ma20_2=False))
    assert rules.should_exit('A', date(2020, 2, 10), pos, row) is None
    row['continuous_close'] = 10.9
    assert rules.should_exit('A', date(2020, 2, 11), pos, row) == 'atr_trail'
    states['A'] = EpisodeState(date(2020, 2, 12), date(2020, 2, 13), 25)
    row['close'] = 10.1
    row['continuous_close'] = 10.1
    assert rules.should_exit('A', date(2020, 2, 14), pos, row) is None


class Market:
    def __init__(self):
        self.row = pd.Series(dict(close=10.5, continuous_close=10.5, ma5=10,
                                 ma20=11, ordinal=2, macd_cross=True, is_entry_eligible=True))

    def bar(self, day, code):
        return self.row

    def close_prices(self, day, field='close'):
        return {'A': float(self.row['close'])}


def setup_add():
    market = Market()
    portfolio = Portfolio(1_000_000)
    portfolio.positions['A'] = Position(shares=5000, cost_amount=50_000,
                                         last_buy_date=date(2020, 1, 2))
    portfolio.cash = 950_000
    states = {'A': EpisodeState(date(2020, 1, 1), date(2020, 1, 2), 1)}
    raw = SimpleNamespace(_pending_exit_shares={})
    executor = ConfirmAddExecutor(lambda *a: [], states=states, raw=raw,
                                  variant='macd_cross', strong_dates=set())
    return executor, portfolio, market, states


def test_add_only_once_does_not_consume_new_slot_or_reset_clock():
    ex, p, m, states = setup_add()
    orders = ex(date(2020, 1, 3), p, m)
    assert len(orders) == 1 and orders[0].reason == 'add_macd_cross'
    assert orders[0].quantity % 100 == 0
    assert orders[0].quantity * 10.5 <= .1 * 1_002_500 - 52_500
    # No fill/rejection: the request must still not repeat.
    assert ex(date(2020, 1, 6), p, m) == []
    assert states['A'].first_fill_date == date(2020, 1, 2)


@pytest.mark.parametrize('block', ['pending_sell', 'risk', 'loss', 'late', 'cash'])
def test_add_is_blocked_for_exit_risk_loss_age_or_cash(block):
    ex, p, m, states = setup_add()
    if block == 'pending_sell':
        ex.raw._pending_exit_shares['A'] = 5000
    elif block == 'risk':
        ex.strong_dates.add(date(2020, 1, 3))
    elif block == 'loss':
        m.row['close'] = 9.9
    elif block == 'late':
        m.row['ordinal'] = 11  # 11th observation since first fill
    elif block == 'cash':
        p.cash = 0
    assert ex(date(2020, 1, 3), p, m) == []


def test_initial_order_halved_and_rejected_episode_removed():
    initial = OrderRequest('1', 'A', OrderSide.BUY, date(2020, 1, 1), date(2020, 1, 1), 1000, reason='entry')
    states = {}
    ex = ConfirmAddExecutor(lambda day, *a: [initial] if day == date(2020, 1, 1) else [],
                            states=states, raw=SimpleNamespace(_pending_exit_shares={}),
                            variant='none', strong_dates=set())
    p, m = Portfolio(1_000_000), Market()
    assert ex(date(2020, 1, 1), p, m)[0].quantity == 500
    assert 'A' in states
    ex(date(2020, 1, 2), p, m)
    assert not states


@pytest.mark.parametrize('reject_add', [False, True])
def test_engine_next_open_add_and_persistent_exit(reject_add):
    from core.quant.engine.backtest import BacktestEngine
    from core.quant.engine.costs import CostModel
    from core.quant.research.cash_breadth_reversal_backtest import HIT_COLUMN, SCORE_COLUMN
    from core.quant.research.strategy_one_d23 import strategy_for_d23_variant
    from core.quant.service import _SignalExecutor
    days = pd.bdate_range('2020-01-01', periods=7).date
    bars = pd.DataFrame({
        'ts_code': ['A']*7, 'trade_date': days,
        'open': [10,10,11,11,9,9,9], 'close': [10,10,11,11,9,9,9],
        'continuous_close': [10,10,11,11,9,9,9],
        'high': [10,10,11,11,9,9,9], 'low': [10,10,11,11,9,9,9],
        'up_limit': [100]*7, 'down_limit': [.01]*7,
        'volume_shares': [1_000_000]*7, 'is_tradable': [True]*7,
        'is_entry_eligible': [True]*7, 'is_st_approx': [False]*7,
        'is_suspended': [False]*7, 'ordinal': range(7), 'ma5': [9]*7,
        'ma20': [12]*7, 'macd_cross': [False,False,True,True,False,False,False],
    })
    if reject_add:
        bars.loc[3,'up_limit'] = 11  # add cannot fill at limit-up
    bars.loc[5,'down_limit'] = 9  # risk sale stays pending for one more day
    signals = pd.DataFrame({'ts_code':['A'],'trade_date':[days[0]],HIT_COLUMN:[True],SCORE_COLUMN:[1.]})
    spec = strategy_for_d23_variant('recent_cohort_any_loss_cap5')
    states = {}
    costs = CostModel()
    raw = _SignalExecutor(spec, signals, ResearchExitRules(states,'hold20'), costs)
    provider = ConfirmAddExecutor(raw, states=states, raw=raw, variant='macd_cross', strong_dates=set())
    result = BacktestEngine(bars, 1_000_000., costs).run(provider)
    buys = [f for f in result.fills if f.side == OrderSide.BUY]
    assert len(buys) == (1 if reject_add else 2)
    assert buys[0].trade_date == days[1]
    if not reject_add:
        assert buys[1].trade_date == days[3]
    sells = [f for f in result.fills if f.side == OrderSide.SELL]
    assert len(sells) == 1 and sells[0].trade_date == days[6]
    assert provider.audit['add_orders'] == 1
    assert result.final_portfolio.cash >= 0
    assert not states
