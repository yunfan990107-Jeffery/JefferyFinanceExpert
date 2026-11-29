from datetime import date
import importlib

import pandas as pd
import pytest


def module():
    try:
        return importlib.import_module("core.strategy_two.controls")
    except ModuleNotFoundError:
        pytest.fail("frozen-control event requests are not implemented")


def sample():
    targets = pd.DataFrame(dict(policy=["basic_h5","strong_h5"],ts_code=["600000.SH"]*2,
                                signal_date=[date(2024,1,2)]*2,return_10=[1000,-999]))
    matches = pd.DataFrame(dict(ts_code=["600000.SH"]*2,trade_date=[date(2024,1,2)]*2,
                                variant=["entry_basic","entry_strong"],matched=[True,True],
                                control_0=["600001.SH"]*2,control_1=["600002.SH"]*2,control_2=["600003.SH"]*2))
    return targets,matches


def test_control_requests_use_keys_not_future_results_and_reuse_identical_events():
    targets,matches = sample()
    result = module().build_control_requests(targets,matches)
    assert len(result) == 3
    assert set(result.columns) == {"ts_code","signal_date","horizon","exit_mode"}
    targets["return_10"] *= -1000
    pd.testing.assert_frame_equal(result,module().build_control_requests(targets,matches))


def test_unmatched_cases_do_not_get_replaced_with_surviving_controls():
    targets,matches = sample()
    matches["matched"] = False
    assert module().build_control_requests(targets,matches).empty


def test_unknown_policy_fails_instead_of_silently_dropping_target():
    targets,matches = sample()
    targets.loc[0,"policy"] = "new_winner"
    with pytest.raises(ValueError,match="policy"):
        module().build_control_requests(targets,matches)
