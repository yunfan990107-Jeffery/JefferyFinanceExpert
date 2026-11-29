import json
from pathlib import Path

import pytest

from core import long_term
from core import long_term_research as published
from core.research_runs import Study, run_study
from core.strategy_platform.storage import digest
from scripts import portfolio_research as cli


PAGE_DIGEST = "2fe00a2876722d6f3d3158b9ec5a05328e7c81b2e12af10dec4df51afb7d3eb2"


def sealed_run(root, *, key=None, valid=True):
    # No writes to the real page or real run store. The changed Sharpe ratio
    # makes a successful selection observable independently of its run ID.
    source = json.loads(published.ARCHIVE.read_text(encoding="utf-8"))
    source["windows"]["到2026年"][0]["model"]["按缺口补仓"]["sharpe"] += 0.1
    if not valid:
        source["windows"]["固定5年"].pop()
    study = Study(key or published.KEY, published.SOURCE.name, root, (), (), {}, (),
                  (), published.RESULT)

    def compute(stage):
        (stage / published.RESULT).write_text(json.dumps(source, ensure_ascii=False), encoding="utf-8")
        return {"passed": True}

    return run_study(study, root, compute)["run_id"]


def test_page_only_switches_after_explicit_publication(tmp_path, monkeypatch):
    monkeypatch.setattr(published, "OUTPUT_ROOT", tmp_path)
    before = long_term.research()
    assert digest(before) == PAGE_DIGEST
    assert not (tmp_path / published.SOURCE.name).exists()
    run_id = sealed_run(tmp_path)
    assert long_term.research() == before
    assert cli.main(["publish", run_id, "--output-root", str(tmp_path)]) == 0
    after = long_term.research()
    assert after["records"][0]["sharpe"] == pytest.approx(before["records"][0]["sharpe"] + 0.1)
    assert cli.main(["publish", "archive", "--output-root", str(tmp_path)]) == 0
    assert long_term.research() == before


@pytest.mark.parametrize("defect", ["tampered", "incomplete", "other-study", "../archive"])
def test_publication_rejects_invalid_run_and_keeps_current_page(tmp_path, monkeypatch, defect):
    monkeypatch.setattr(published, "OUTPUT_ROOT", tmp_path)
    run_id = sealed_run(tmp_path, key="other" if defect == "other-study" else None,
                        valid=defect != "incomplete")
    if defect == "tampered":
        (tmp_path / published.SOURCE.name / run_id / published.RESULT).write_text("{}", encoding="utf-8")
    if defect == "../archive":
        run_id = defect
    assert cli.main(["publish", run_id, "--output-root", str(tmp_path)]) != 0
    assert digest(long_term.research()) == PAGE_DIGEST


def test_page_detects_selected_artifact_and_archive_changes(tmp_path, monkeypatch):
    monkeypatch.setattr(published, "OUTPUT_ROOT", tmp_path)
    run_id = sealed_run(tmp_path)
    assert cli.main(["publish", run_id, "--output-root", str(tmp_path)]) == 0
    (tmp_path / published.SOURCE.name / run_id / published.RESULT).write_bytes(b"{}")
    with pytest.raises(ValueError, match="校验"):
        long_term.research()
    assert cli.main(["publish", "archive", "--output-root", str(tmp_path)]) == 0
    bad = tmp_path / "archive.json"
    bad.write_bytes(b"{}")
    monkeypatch.setattr(published, "ARCHIVE", bad)
    with pytest.raises(ValueError, match="校验"):
        long_term.research()
