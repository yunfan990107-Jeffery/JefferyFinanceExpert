import importlib
import json

import pandas as pd
import pytest

from tests.strategy_two.test_inputs import source


def module():
    try:
        return importlib.import_module("core.strategy_two.runner")
    except ModuleNotFoundError:
        pytest.fail("strategy-two event runner is not implemented")


def test_exactly_thirteen_registered_policies():
    policies = module().policy_specs()
    assert len(policies) == 13
    assert len({p["id"] for p in policies}) == 13
    assert next(p for p in policies if p["id"] == "basic_h5")["horizon"] == 5
    assert len([p for p in policies if p["exit_mode"] == "first_non_red"]) == 1


def test_runner_uses_frozen_matches_and_keeps_all_attempt_statuses(source, tmp_path):
    from core.strategy_two.inputs import build_input_bundle
    from core.strategy_two.matching import build_matches
    database, bars = source
    bundle, matches, output = (tmp_path / name for name in ("bundle", "matches", "events"))
    inputs = build_input_bundle(database, bundle, start=bars.trade_date.iloc[113])
    build_matches(database, bundle, matches)
    result = module().run_targets(database, bundle, matches, output, policies=["basic_h5"])
    assert result["status"] == "complete"
    assert result["counts"]["basic_h5"]["raw_signals"] == inputs["features"]["entry_basic"]
    events = pd.concat([pd.read_parquet(output / part["path"]) for part in result["parts"]])
    count = result["counts"]["basic_h5"]
    assert len(events) + count["held_skips"] == count["raw_signals"]
    assert set(events.status) <= {"closed", "rejected", "open", "open_delisted", "pending_entry"}
    assert json.loads((output / "manifest.json").read_text(encoding="utf-8"))["matching_manifest_sha256"]
    with pytest.raises(FileExistsError):
        module().run_targets(database, bundle, matches, output, policies=["basic_h5"])


def test_runner_rejects_unregistered_policies_before_creating_output(tmp_path):
    with pytest.raises(ValueError, match="policy"):
        module().run_targets(tmp_path/"db",tmp_path/"bundle",tmp_path/"matches",tmp_path/"output",policies=["profit_optimized_999"])
    assert not (tmp_path/"output").exists()
