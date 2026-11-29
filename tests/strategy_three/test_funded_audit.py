import importlib

import pandas as pd
import pytest

from core.strategy_three.calendar_study import export_account
from core.strategy_three.strict12_capacity import make_account
from tests.strategy_three.test_strict12_account import inputs


def auditor():
    try:
        return importlib.import_module('core.strategy_three.funded_audit').audit_account
    except ModuleNotFoundError:
        pytest.fail('independent variable-capacity ledger audit not implemented')


def saved(tmp_path):
    days, frame = inputs(70, tuple(f'600{i:03}.SH' for i in range(35)))
    actions = pd.DataFrame([dict(ts_code='600000.SH', record_date=days[2],
        ex_date=days[3], pay_date=days[15], div_listdate=days[26], cash_div=.2, stk_div=.1)])
    # This synthetic all-signal day tests a funded 30-position account, including
    # a late-listed corporate-action entitlement where that stock was selected.
    a = make_account(dict(name='fixture', entry='strict12', policy='fixed20', bp=10,
                         max_positions=30, weight=1/30), days, actions)
    for day, group in frame.groupby('trade_date'):
        a.step(day, group.set_index('ts_code', drop=False))
    export_account(a, tmp_path / 'account')
    return days


def test_independent_auditor_supports_registered_capacity_and_detects_wrong_cap(tmp_path):
    days = saved(tmp_path)
    result = auditor()(tmp_path / 'account', days, max_positions=30)
    assert result['cycles'] == 30 and result['cash_max_error'] < 1e-7
    with pytest.raises(AssertionError, match='capacity'):
        auditor()(tmp_path / 'account', days, max_positions=10)


def test_independent_auditor_rejects_cash_tampering(tmp_path):
    days = saved(tmp_path)
    frame = pd.read_parquet(tmp_path / 'account/nav.parquet')
    frame.loc[2, 'cash'] += 1
    frame.to_parquet(tmp_path / 'account/nav.parquet', index=False)
    with pytest.raises(AssertionError, match='cash'):
        auditor()(tmp_path / 'account', days, max_positions=30)
