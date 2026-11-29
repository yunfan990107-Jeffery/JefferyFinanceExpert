import copy

import pytest


def test_audit_rebuilds_real_fills_and_rejects_tampered_cash_or_shares():
    from core.strategy_three.exit_audit import audit_event
    from tests.strategy_three.test_exit_replay import engine
    from tests.strategy_two.test_execution import sample
    bars=sample(30)
    event=engine(bars).event_policy(bars.trade_date.iloc[0],'fixed10')
    audit_event(event)
    corrupt=copy.deepcopy(event);corrupt['return_10']+=.01
    with pytest.raises(AssertionError):
        audit_event(corrupt)
    corrupt=copy.deepcopy(event);corrupt['ledger'][-1]['quantity']+=100
    with pytest.raises(AssertionError):
        audit_event(corrupt)
