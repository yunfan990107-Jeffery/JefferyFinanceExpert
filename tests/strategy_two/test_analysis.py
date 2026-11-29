from datetime import date
import importlib
import json

import numpy as np
import pandas as pd
import pytest


def module():
    try:
        return importlib.import_module("core.strategy_two.analysis")
    except ModuleNotFoundError:
        pytest.fail("paired event analysis is not implemented")


def data():
    flag = dict(ca_approx=False,feature_anomaly_recent=False,holding_anomaly=False,unmodeled_action=False)
    target = pd.DataFrame([dict(policy="basic_h5",ts_code="600000.SH",signal_date=date(2024,1,2),status="closed",
                                entry_quantity=1000,return_10=0.05,return_20=0.045,mark_return_10=0.05,mark_return_20=0.045,**flag)])
    matches = pd.DataFrame([dict(ts_code="600000.SH",trade_date=date(2024,1,2),variant="entry_basic",matched=True,
                                control_0="600001.SH",control_1="600002.SH",control_2="600003.SH",distance=0.03,max_rank_gap=0.02)])
    controls = pd.DataFrame([dict(ts_code=f"60000{i+1}.SH",signal_date=date(2024,1,2),horizon=5,exit_mode="fixed",status="closed",
                                  return_10=v,return_20=v-0.005,mark_return_10=v,mark_return_20=v-0.005,**flag) for i,v in enumerate([0.01,0.02,0.03])])
    return target,matches,controls


def test_paired_delta_averages_frozen_three_controls():
    result = module().paired_events(*data())
    assert len(result)==1
    assert result.increment_10.iloc[0] == pytest.approx(0.03)
    assert result.increment_20.iloc[0] == pytest.approx(0.03)
    assert result.clean_pair.iloc[0]


def test_rejected_targets_and_dirty_controls_are_not_silently_deleted():
    targets,matches,controls = data()
    targets["status"],targets["return_10"] = "rejected",0.0
    controls.loc[0,"ca_approx"] = True
    result = module().paired_events(targets,matches,controls)
    assert len(result)==1
    assert result.increment_10.iloc[0] == pytest.approx(-0.02)
    assert not result.clean_pair.iloc[0]


def test_duplicate_counterfactual_labels_are_rejected():
    target,matches,controls = data()
    with pytest.raises(ValueError,match="duplicate"):
        module().paired_events(target,matches,pd.concat([controls,controls.iloc[[0]]]))


def test_cluster_bootstrap_and_holm_keep_predeclared_family_size():
    calendar = list(pd.bdate_range("2024-01-02",periods=60).date)
    result = module().block_interval(pd.DataFrame(dict(signal_date=calendar,increment_10=[0.02]*60)),calendar,n_resamples=200)
    assert result["low"] == pytest.approx(0.02)
    assert result["high"] == pytest.approx(0.02)
    adjusted = module().holm([0.01,0.04],family_size=13)
    assert adjusted == pytest.approx([0.13,0.48])


@pytest.fixture
def report_inputs(tmp_path):
    from core.strategy_two.inputs import sha256_file
    target,matches,controls = data()
    roots = {name:tmp_path/name for name in ("targets","matches","controls")}
    for name,frame in (("targets",target),("matches",matches),("controls",controls)):
        roots[name].mkdir()
        frame.to_parquet(roots[name]/"part.parquet",index=False)
        meta = dict(status="complete",parts=[dict(path="part.parquet",rows=len(frame),sha256=sha256_file(roots[name]/"part.parquet"))])
        if name=="targets":
            meta.update(matching_directory=str(roots["matches"]),policies=[dict(id="basic_h5")],
                        calendar=[str(d) for d in pd.bdate_range("2024-01-02",periods=60).date],evaluation_signal_end="2024-02-01")
        (roots[name]/"manifest.json").write_text(json.dumps(meta),encoding="utf-8")
    targets_meta = json.loads((roots["targets"]/"manifest.json").read_text(encoding="utf-8"))
    targets_meta["matching_manifest_sha256"] = sha256_file(roots["matches"]/"manifest.json")
    (roots["targets"]/"manifest.json").write_text(json.dumps(targets_meta),encoding="utf-8")
    controls_meta = json.loads((roots["controls"]/"manifest.json").read_text(encoding="utf-8"))
    controls_meta.update(target_manifest_sha256=sha256_file(roots["targets"]/"manifest.json"),
                         matching_manifest_sha256=sha256_file(roots["matches"]/"manifest.json"))
    (roots["controls"]/"manifest.json").write_text(json.dumps(controls_meta),encoding="utf-8")
    return roots


def test_report_records_partial_matrix_instead_of_claiming_thirteen_completed(report_inputs,tmp_path):
    result = module().write_report(report_inputs["targets"],report_inputs["controls"],tmp_path/"report")
    assert not result["full_registered_matrix"]
    assert result["summary"][0]["mean_increment_10"] == pytest.approx(0.03)
    assert result["summary"][0]["mean_control_point"] == pytest.approx(0.02)
    assert result["summary"][0]["closed_p05"] == pytest.approx(0.05)
    assert (tmp_path/"report"/"periods.csv").is_file()
    assert (tmp_path/"report"/"matching-profile.csv").is_file()
    assert result["kind"] == "outcome_evaluation_only_not_features"


def test_report_rejects_changed_matching_manifest(report_inputs,tmp_path):
    path = report_inputs["matches"]/"manifest.json"
    meta = json.loads(path.read_text(encoding="utf-8"));meta["changed"] = True
    path.write_text(json.dumps(meta),encoding="utf-8")
    with pytest.raises(ValueError,match="matching"):
        module().write_report(report_inputs["targets"],report_inputs["controls"],tmp_path/"bad-report")


def test_unclosed_full_loss_sensitivity_retains_target_and_control_positions():
    targets,matches,controls = data()
    targets["status"] = "open_delisted"
    targets["mark_return_10"] = -0.4
    targets["mark_return_20"] = -0.401
    controls.loc[0,"status"] = "open"
    result = module().paired_events(targets,matches,controls)
    assert result.target_loss100_10.iloc[0] == -1.0
    assert result.control_loss100_10.iloc[0] == pytest.approx((-1+0.02+0.03)/3)
    assert result.increment_loss100_10.iloc[0] == pytest.approx(-1-(-1+0.02+0.03)/3)
    assert not result.clean_pair.iloc[0]
