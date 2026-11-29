import json
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from threading import Event

import pytest

from core.research_runs import Study, run_study
from core.strategy_platform.storage import digest, read_json, write_json


@pytest.fixture
def study(tmp_path):
    (tmp_path / "净值.csv").write_text("1", encoding="utf-8")
    (tmp_path / "model.py").write_text("x = 1", encoding="utf-8")
    return Study("demo", "试验", tmp_path, ("净值.csv",), ("model.py",),
                 {"fee": 0.01}, (), ("报告.md",), "报告.md")


def success(folder):
    (folder / "报告.md").write_text("result", encoding="utf-8")
    return {"passed": True}


def inventory(folder):
    return {p.relative_to(folder): (p.stat().st_mtime_ns, p.read_bytes())
            for p in folder.rglob("*") if p.is_file()}


def test_check_and_hit_write_nothing(study, tmp_path):
    root = tmp_path / "结果"
    assert run_study(study, root, success, check=True)["status"] == "missing"
    assert not root.exists()
    calls = []

    def compute(out):
        calls.append(out)
        return success(out)

    first = run_study(study, root, compute)
    before = inventory(root)
    for check in (True, False):
        again = run_study(study, root, compute, check=check)
        assert again["status"] == "reusable" and not again["computed"]
        assert again["run_id"] == first["run_id"]
    assert inventory(root) == before and len(calls) == 1
    assert first["computed"]


def test_identity_uses_inputs_code_and_parameters(study, tmp_path):
    def key(study):
        return run_study(study, tmp_path / "out", success, check=True)["run_id"]
    keys = [key(study), key(replace(study, parameters={"fee": 0.02}))]
    for file in (*study.inputs, *study.code):
        (tmp_path / file).write_text("changed", encoding="utf-8")
        keys.append(key(study))
    assert len(set(keys)) == 4
    with pytest.raises(ValueError):
        key(replace(study, parameters={"fee": float("nan")}))


@pytest.mark.parametrize("damage", ["changed", "missing", "extra", "manifest"])
def test_corruption_never_recomputed(study, tmp_path, damage):
    root = tmp_path / "out"
    result = run_study(study, root, success)
    folder = root / study.folder / result["run_id"]
    report = folder / "报告.md"
    if damage == "changed":
        report.write_text("other", encoding="utf-8")
    elif damage == "missing":
        report.unlink()
    elif damage == "manifest":
        manifest = folder / "manifest.json"
        info = json.loads(manifest.read_text(encoding="utf-8"))
        info["verification"]["passed"] = False
        manifest.write_text(json.dumps(info), encoding="utf-8")
    else:
        (folder / "unexpected.txt").touch()
    before = inventory(root)
    for check in (True, False):
        observed = run_study(study, root, pytest.fail, check=check)
        assert observed["status"] == "invalid" and observed["reason"]
    assert before == inventory(root)


def test_failed_attempt_can_retry(study, tmp_path):
    root = tmp_path / "out"
    def fail(out):
        success(out)
        raise ValueError("interrupted")
    with pytest.raises(ValueError, match="interrupted"):
        run_study(study, root, fail)
    assert run_study(study, root, success, check=True)["status"] == "missing"
    assert run_study(study, root, success)["computed"]


def test_check_rejects_drift_from_upstream_manifest(study, tmp_path):
    pinned = replace(study, pinned_inputs=((study.inputs[0], "incorrect"),))
    with pytest.raises(ValueError, match="净值.csv"):
        run_study(pinned, tmp_path / "out", pytest.fail, check=True)
    assert not (tmp_path / "out").exists()


def test_input_drift_prevents_publication(study, tmp_path):
    root = tmp_path / "out"
    def compute(out):
        (study.base / study.inputs[0]).write_text("updated", encoding="utf-8")
        return success(out)
    with pytest.raises(ValueError):
        run_study(study, root, compute)
    assert not list(root.rglob("manifest.json"))


def test_parameter_drift_prevents_publication(study, tmp_path):
    root = tmp_path / "out"
    def compute(out):
        study.parameters["fee"] += .01
        return success(out)
    with pytest.raises(ValueError):
        run_study(study, root, compute)
    assert not list(root.rglob("manifest.json"))


def test_same_id_single_writer(study, tmp_path):
    entered, release = Event(), Event()
    root = tmp_path / "out"
    def compute(out):
        entered.set()
        assert release.wait(10)
        return success(out)
    with ThreadPoolExecutor(2) as pool:
        first = pool.submit(run_study, study, root, compute)
        try:
            assert entered.wait(10)
            assert run_study(study, root, pytest.fail)["status"] == "busy"
        finally:
            release.set()
        assert first.result()["computed"]
    assert run_study(study, root, pytest.fail)["status"] == "reusable"


def test_approved_predecessor_reuses_only_exact_pair_and_keeps_original_files(study, tmp_path):
    from core.research_runs import ApprovedRun

    output = tmp_path / "out"
    original = run_study(study, output, success)
    manifest = read_json(study.base / original["manifest"])
    (study.base / "adapter.py").write_text("# same calculation, extracted", encoding="utf-8")
    migrated = replace(study, code=(*study.code, "adapter.py"))
    current_id = digest(migrated.identity())
    approved = ApprovedRun(current_id, original["run_id"], manifest["manifest_hash"])
    before = inventory(output)
    for check in (True, False):
        hit = run_study(migrated, output, pytest.fail, check=check, approved=approved)
        assert (hit["status"], hit["run_id"], hit["manifest"]) == (
            "reusable", original["run_id"], original["manifest"])
        assert not hit["computed"] and hit["new_result_bytes"] == 0
    assert inventory(output) == before

    different = replace(migrated, parameters={"fee": 0.05})
    miss = run_study(different, output, pytest.fail, check=True, approved=approved)
    assert miss["status"] == "missing" and miss["run_id"] != original["run_id"]
    fresh = run_study(migrated, tmp_path / "empty", success, approved=approved)
    assert fresh["run_id"] == current_id and fresh["computed"]


def test_approved_predecessor_rejects_resealed_replacement(study, tmp_path):
    from core.research_runs import ApprovedRun

    root = tmp_path / "out"
    original = run_study(study, root, success)
    path = study.base / original["manifest"]
    manifest = read_json(path)
    migrated = replace(study, code=())
    approved = ApprovedRun(digest(migrated.identity()), original["run_id"], manifest.pop("manifest_hash"))
    manifest["verification"]["other"] = "different evidence"
    write_json(path, dict(manifest, manifest_hash=digest(manifest)))
    before = inventory(root)
    assert run_study(migrated, root, pytest.fail, approved=approved)["status"] == "invalid"
    assert inventory(root) == before


def test_inspect_stored_run_checks_content_address_and_artifacts(study, tmp_path):
    from core.research_runs import inspect_stored_run

    original = run_study(study, tmp_path / "out", success)
    path = study.base / original["manifest"]
    manifest = read_json(path)
    assert inspect_stored_run(path.parent) == manifest
    forged = dict(manifest)
    del forged["manifest_hash"]
    forged["identity"]["parameters"]["fee"] = 0.05
    write_json(path, dict(forged, manifest_hash=digest(forged)))
    with pytest.raises(ValueError):
        inspect_stored_run(path.parent)
    with pytest.raises(ValueError):
        inspect_stored_run(tmp_path / "missing")


def test_manifest_rejects_nonfinite_identity_that_hashes_as_null(study, tmp_path):
    from core.research_runs import inspect_stored_run

    study = replace(study, parameters={"seed": None})
    original = run_study(study, tmp_path / "out", success)
    path = study.base / original["manifest"]
    manifest = read_json(path)
    manifest["identity"]["parameters"]["seed"] = float("nan")
    path.write_text(json.dumps(manifest), encoding="utf-8")
    with pytest.raises(ValueError):
        inspect_stored_run(path.parent)
