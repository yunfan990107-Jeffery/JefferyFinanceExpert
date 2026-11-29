from datetime import date
import importlib
import json

import pytest

from tests.strategy_two.test_inputs import source


def module():
    try:
        return importlib.import_module("core.strategy_two.verify")
    except ModuleNotFoundError:
        pytest.fail("input validation/implementation snapshot is not implemented")


def test_verification_certifies_shards_and_keeps_initial_audit(source, tmp_path):
    from core.strategy_two.inputs import build_input_bundle, sha256_file
    database, bars = source
    bundle = tmp_path / "bundle"
    build_input_bundle(database, bundle, start=bars.trade_date.iloc[113])
    audit_hash = sha256_file(bundle / "source_audit.json")
    output = tmp_path / "verification"
    result = module().verify_bundle(database, bundle, output)
    assert result["status"] == "pass"
    assert result["parts_checked"] == 1
    assert result["rows"] == 27
    assert sha256_file(bundle / "source_audit.json") == audit_hash
    assert (output / "source_audit_revision2.json").exists()
    assert result["implementation_snapshot_files"] > 200
    assert (output / "implementation/core/strategy_two/data.py").exists()
    with pytest.raises(FileExistsError):
        module().verify_bundle(database, bundle, output)


def test_verification_rejects_tampered_shard_without_overwriting(source, tmp_path):
    from core.strategy_two.inputs import build_input_bundle
    database, bars = source
    bundle = tmp_path / "bundle"
    manifest = build_input_bundle(database, bundle, start=bars.trade_date.iloc[113])
    part = bundle / manifest["parts"][0]["path"]
    with part.open("ab") as handle:
        handle.write(b"bad")
    with pytest.raises(ValueError, match="part hash"):
        module().verify_bundle(database, bundle, tmp_path / "invalid")
    assert not (tmp_path / "invalid").exists()


def test_arbitrary_orchestrator_drift_is_not_waived(source, tmp_path, monkeypatch):
    from core.strategy_two.inputs import build_input_bundle
    database, bars = source
    bundle = tmp_path / "bundle"
    build_input_bundle(database, bundle, start=bars.trade_date.iloc[113])
    verifier = module()
    original = verifier.sha256_file
    monkeypatch.setattr(verifier, "sha256_file", lambda path: "bad-change" if path.name == "inputs.py" else original(path))
    with pytest.raises(ValueError, match="dependency changed"):
        verifier.verify_bundle(database, bundle, tmp_path / "invalid-code")
