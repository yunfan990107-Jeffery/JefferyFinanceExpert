from datetime import date
import importlib

import pandas as pd
import pytest

from tests.strategy_two.test_inputs import source


def module():
    try:
        return importlib.import_module("core.strategy_two.overnight_study")
    except ModuleNotFoundError:
        pytest.fail("bounded overnight orchestration is not implemented")


def test_exactly_eight_policies_without_yellow_or_threshold_search():
    specs = module().specs()
    assert len(specs)==8
    assert {x["variant"] for x in specs}=={"base","volume","price","combined"}
    assert {x["timing"] for x in specs}=={"close_open","open_open"}


def test_control_requests_use_frozen_naked_keys_not_profit_or_variant_survival():
    target = pd.DataFrame([dict(ts_code="600000.SH",signal_date=date(2024,1,2),timing="close_open",variant=v,return_10=r)
                           for v,r in (("base",999),("combined",-999))])
    matches = pd.DataFrame([dict(ts_code="600000.SH",trade_date=date(2024,1,2),variant="entry_naked",matched=True,
                                control_0="600001.SH",control_1="600002.SH",control_2="600003.SH")])
    result = module().control_requests(target,matches)
    assert len(result)==3
    target["return_10"]*= -100
    pd.testing.assert_frame_equal(result,module().control_requests(target,matches))


def test_pairing_keeps_rejected_case_as_zero_and_open_sensitivity():
    flags = dict(ca_approx=False,feature_anomaly_recent=False,holding_anomaly=False,unmodeled_action=False)
    target = pd.DataFrame([dict(policy="close_open__base",variant="base",timing="close_open",ts_code="600000.SH",
                                signal_date=date(2024,1,2),status="rejected",return_10=0.0,return_20=0.0,
                                mark_return_10=float("nan"),mark_return_20=float("nan"),**flags)])
    matches = pd.DataFrame([dict(ts_code="600000.SH",trade_date=date(2024,1,2),variant="entry_naked",matched=True,
                                control_0="600001.SH",control_1="600002.SH",control_2="600003.SH")])
    controls = pd.DataFrame([dict(ts_code=f"60000{i}.SH",signal_date=date(2024,1,2),timing="close_open",status="closed",
                                  return_10=0.02,return_20=0.018,mark_return_10=0.02,mark_return_20=0.018,**flags) for i in (1,2,3)])
    result = module().pair_labels(target,matches,controls)
    assert result.increment_10.iloc[0]==pytest.approx(-0.02)
    assert result.target_point_10.iloc[0]==0
    assert result.clean_pair.iloc[0]


def test_real_schema_end_to_end_preserves_unmatched_cases_and_fresh_output(source,tmp_path):
    from core.strategy_two.inputs import build_input_bundle
    from core.strategy_two.matching import build_matches
    database,bars = source
    bundle,matches,output = (tmp_path/name for name in ("bundle","matches","overnight"))
    build_input_bundle(database,bundle,start=bars.trade_date.iloc[113])
    build_matches(database,bundle,matches)
    protocol = tmp_path/"protocol.md";protocol.write_text("fixed test protocol",encoding="utf-8")
    result = module().run_study(database,bundle,matches,protocol,output)
    assert result["status"]=="complete"
    assert result["requests"]==0
    assert result["counts"]["close_open__base"]["attempts"]>0
    assert (output/"summary.csv").is_file()
    for count in result["counts"].values():
        assert count["attempts"]+count["held_skips"]==count["raw_signals"]
    with pytest.raises(FileExistsError):
        module().run_study(database,bundle,matches,protocol,output)
