import numpy as np
import pytest

from tests.strategy_two.test_inputs import source


def test_case_replay_assertion_handles_nan_and_rejects_economic_drift():
    from core.strategy_two.cases import assert_same_event

    event = dict(status="open",entry_quantity=100,entry_date="2024-01-03",exit_date=None,
                 return_10=np.nan,return_20=np.nan,mark_return_10=-0.5,mark_return_20=-0.502)
    assert_same_event(event,event.copy())
    altered = dict(event,mark_return_10=0.5)
    with pytest.raises(ValueError,match="mark_return_10"):
        assert_same_event(event,altered)


def test_case_export_replays_persisted_real_schema(source,tmp_path):
    from core.strategy_two.inputs import build_input_bundle
    from core.strategy_two.matching import build_matches
    from core.strategy_two.runner import run_targets
    from core.strategy_two.cases import run_cases

    database,bars = source
    bundle,matches,targets,output = (tmp_path/name for name in ("bundle","matches","targets","cases"))
    build_input_bundle(database,bundle,start=bars.trade_date.iloc[113])
    build_matches(database,bundle,matches)
    run_targets(database,bundle,matches,targets,policies=["basic_h5"])
    result = run_cases(database,bundle,targets,output)
    assert result["status"]=="pass"
    assert result["cases"]
    assert result["cases"][0]["event"]["fills"]


def test_case_json_is_standard_and_preserves_boolean_types():
    from core.strategy_two.cases import json_safe
    import json

    value = json_safe(dict(missing=np.nan,flag=np.bool_(True),array=[np.float64(np.inf)]))
    assert value==dict(missing=None,flag=True,array=[None])
    json.dumps(value,allow_nan=False)
