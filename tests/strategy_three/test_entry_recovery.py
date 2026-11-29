import importlib
import pandas as pd
import pytest


def test_control_requests_do_not_conflict_with_target_code_and_preserve_rejects():
    try:
        module=importlib.import_module('core.strategy_three.entry_recovery')
    except ModuleNotFoundError:
        pytest.fail('audited entry recovery is not implemented')
    dates=[pd.Timestamp('2020-01-02').date()]*3
    targets=pd.DataFrame(dict(cohort='strict_four',group='baseline',policy='fixed20',
        ts_code=['T1','T2','T3'],signal_date=dates,status=['closed','rejected','closed']))
    links=targets[['cohort','group','ts_code','signal_date']].rename(columns={'signal_date':'trade_date'})
    links['matched']=[True,True,False]
    for i in range(3):links[f'control_{i}']=f'peer{i}'
    expected=pd.DataFrame(dict(ts_code=['peer0','peer1','peer2'],signal_date=dates,policy='fixed20'))
    pd.testing.assert_frame_equal(module.control_requests(targets,links),expected)
