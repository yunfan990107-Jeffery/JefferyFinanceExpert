import pandas as pd
import json
from datetime import date

from core.quant.research.strategy_one_d31 import assess_stage, daily_win_difference


def test_discovery_choice_does_not_peek_at_final_and_failure_is_not_replaced():
    base = dict(candidate_id='base', annualized_return=.15, max_drawdown=.20,
                discovery_portfolio_annualized_return=.15, discovery_portfolio_max_drawdown=.20,
                discovery_portfolio_sharpe=1., confirmation_portfolio_annualized_return=.12,
                confirmation_portfolio_max_drawdown=.20, final_portfolio_annualized_return=.18,
                final_portfolio_max_drawdown=.20, add_fill_count=0)
    a = dict(base, candidate_id='a', discovery_portfolio_annualized_return=.18,
             discovery_portfolio_max_drawdown=.18, discovery_portfolio_sharpe=1.3,
             confirmation_portfolio_annualized_return=.10)
    b = dict(base, candidate_id='b', discovery_portfolio_annualized_return=.17,
             discovery_portfolio_max_drawdown=.19, discovery_portfolio_sharpe=1.1,
             final_portfolio_annualized_return=100.)
    result = assess_stage([a, b], base, 'exit')
    assert result['selected'] == 'a'
    assert not result['passed']


def test_paired_date_win_rates_only_compare_shared_dates():
    a = pd.DataFrame(dict(signal_date=['2020-01-02','2020-01-02','2020-01-03'], net_pnl=[1,-1,5]))
    b = pd.DataFrame(dict(signal_date=['2020-01-02','2020-01-02','2020-01-06'], net_pnl=[-1,-1,-5]))
    result = daily_win_difference(a,b)
    assert len(result) == 1 and result.iloc[0] == .5


def test_audit_serializes_open_position_dates(tmp_path):
    from core.quant.research.strategy_one_d31 import _write_json
    target = tmp_path / 'audit.json'
    _write_json(target, {'open': {'last_buy_date': date(2020, 1, 2)}})
    assert json.loads(target.read_text())['open']['last_buy_date'] == '2020-01-02'


def test_strong_regime_does_not_require_an_entry_candidate():
    from core.quant.research.strategy_one_d31 import market_strong_dates
    day = date(2020, 1, 2)
    context = pd.DataFrame({'trade_date':[day], 'breadth_rebound_hit':[False]})
    market = pd.DataFrame({'trade_date':[day], 'advancer_ratio':[.9], 'above_ma60_ratio':[.4]})
    assert market_strong_dates(context, market) == {day}
