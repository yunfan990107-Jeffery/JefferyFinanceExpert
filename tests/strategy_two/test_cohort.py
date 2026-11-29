from datetime import date

import pandas as pd

from tests.strategy_two.test_inputs import source


def test_common_entries_use_actual_h20_entries_not_successful_exits():
    from core.strategy_two.cohort import common_entry_requests

    frame = pd.DataFrame([
        dict(policy="basic_h20",ts_code="600000.SH",signal_date=date(2024,1,2),entry_quantity=100,status="open"),
        dict(policy="basic_h20",ts_code="600001.SH",signal_date=date(2024,1,2),entry_quantity=0,status="rejected"),
        dict(policy="naked_h20",ts_code="600002.SH",signal_date=date(2024,1,3),entry_quantity=100,status="closed"),
        dict(policy="basic_h5",ts_code="600003.SH",signal_date=date(2024,1,4),entry_quantity=100,status="closed"),
    ])
    result = common_entry_requests(frame)
    assert len(result)==9  # basic: 4 fixed + non-red; naked: 4 fixed
    assert set(result.ts_code)=={"600000.SH","600002.SH"}
    changed = frame.copy(); changed["status"] = "closed"
    pd.testing.assert_frame_equal(result,common_entry_requests(changed))


def test_cohort_replay_writes_bound_summary(source,tmp_path):
    from core.strategy_two.inputs import build_input_bundle
    from core.strategy_two.matching import build_matches
    from core.strategy_two.runner import run_targets
    from core.strategy_two.cohort import run_cohort

    database,bars = source
    bundle,matches,targets,output = (tmp_path/name for name in ("bundle","matches","targets","cohort"))
    build_input_bundle(database,bundle,start=bars.trade_date.iloc[113])
    build_matches(database,bundle,matches)
    run_targets(database,bundle,matches,targets,policies=["basic_h20"])
    result = run_cohort(database,bundle,targets,output)
    assert result["status"]=="complete"
    assert result["rows"]==result["requests"]>0
    assert (output/"summary.csv").is_file()
    frame = pd.read_csv(output/"summary.csv")
    assert set(frame.policy)=={"basic_h2","basic_h5","basic_h10","basic_h20","basic_non_red"}
    assert frame.loc[frame.policy=="basic_h20","paired_delta_h20"].iloc[0]==0
