from dataclasses import replace

import pytest

from core.strategy_platform.storage import digest
from scripts.run_study import definition


def test_registry_and_unrelated_adapters_do_not_invalidate_runs(tmp_path):
    studies = [definition(key) for key in ("gold", "index-exits")]
    gold, exits = [replace(study, base=tmp_path, inputs=(), pinned_inputs=()) for study in studies]
    for name in (*gold.code, *exits.code, "scripts/run_study.py"):
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("v1", encoding="utf-8")

    def ids():
        return digest(gold.identity()), digest(exits.identity())

    first = ids()
    (tmp_path / "scripts/run_study.py").write_text("# register another study", encoding="utf-8")
    assert ids() == first
    adapter = tmp_path / "scripts/studies/gold.py"
    adapter.write_text("# updated gold validation", encoding="utf-8")
    second = ids()
    assert second[0] != first[0] and second[1] == first[1]
    gold.parameters["main_fee"] = 0.01
    third = ids()
    assert third[0] != second[0] and third[1] == second[1]
    (tmp_path / "scripts/studies/common.py").write_text("# shared computation change", encoding="utf-8")
    final = ids()
    assert final[0] != third[0] and final[1] != third[1]


def test_missing_study_report_is_not_published_as_an_empty_reproduction_note(tmp_path):
    from scripts.studies.common import run_steps

    study = definition("gold")
    with pytest.raises(FileNotFoundError):
        run_steps(study, tmp_path, ())
    assert not (tmp_path / study.report).exists()
