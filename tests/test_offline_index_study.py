import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

import pandas as pd
import pytest


RESEARCH = Path(__file__).resolve().parents[1] / "投资管理与规划" / "研究"
STUDY = "卖出机制对比-2026-11-23"
UPSTREAM = "递增分批与资金节流-2026-11-22"
GROUPS = ("300_5y", "300_10y", "chinext_5y", "chinext_10y", "1000_5y", "1000_10y", "star_5y", "star_3y")


@pytest.fixture
def sample_study(tmp_path):
    research = tmp_path / "仓库" / "投资管理与规划" / "研究"
    study = research / STUDY
    upstream = research / UPSTREAM
    study.mkdir(parents=True)
    (upstream / "inputs").mkdir(parents=True)
    for script in ("exit_engine.py", "run_exits.py", "analyze.py", "verify.py", "report.py"):
        shutil.copyfile(RESEARCH / STUDY / script, study / script)
    shutil.copyfile(RESEARCH / UPSTREAM / "adaptive.py", upstream / "adaptive.py")
    dates = pd.bdate_range("2025-01-02", periods=6)
    prices = [100, 100, 100, 120, 126, 116]
    data = pd.DataFrame(
        {"price": prices, "asset": prices, "pe": [10, 11, 12, 21, 20, 18], "rank": [.1, .1, .2, .9, .9, .9]},
        index=dates,
    )
    manifest = []
    for group in GROUPS:
        path = upstream / "inputs" / f"{group}.csv"
        data.to_csv(path)
        manifest.append(dict(group=group, rows=len(data), start="2025-01-02", end="2025-01-09",
                             exploratory=group == "star_3y", sha256=hashlib.sha256(path.read_bytes()).hexdigest()))
    (upstream / "data_manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    (study / "研究报告.md").write_text("已发表的报告", encoding="utf-8")
    return study, upstream, tmp_path / "独立输出"


def run_script(study, script, output):
    return subprocess.run(
        [sys.executable, "-B", str(study / script), "--run-dir", str(output)],
        cwd=output.parent, capture_output=True, encoding="utf-8",
        env={**os.environ, "PYTHONIOENCODING": "utf-8"}, timeout=60,
    )


def test_four_index_steps_share_outputs_and_replay_upstream_without_copying(sample_study):
    study, upstream, output = sample_study
    before = {p.name: p.stat().st_mtime_ns for p in study.iterdir()}
    for script in ("run_exits.py", "analyze.py", "verify.py", "report.py"):
        proc = run_script(study, script, output)
        assert proc.returncode == 0, proc.stderr
        assert before == {p.name: p.stat().st_mtime_ns for p in study.iterdir()}
    assert not (output / "inputs").exists()
    manifest = json.loads((output / "data_manifest.json").read_text(encoding="utf-8"))
    for row in manifest:
        assert study.parents[2] / row["source_path"] == upstream / "inputs" / f"{row['group']}.csv"
    details = json.loads((output / "details.json").read_text(encoding="utf-8"))
    verification = json.loads((output / "verification.json").read_text(encoding="utf-8"))
    assert verification["passed"] and verification["input_hashes"] == 8
    assert verification["paths"] == len(details) == len(list((output / "paths").glob("*.csv")))
    assert verification["trade_records"] > 0
    assert verification["old_pe_equivalence_cases"] == verification["batch_scalar_cases"] == 16
    report = (output / "研究报告.md").read_text(encoding="utf-8")
    assert "2025-01-09" in report and "2026-11-20" not in report
    assert "scripts.run_study index-exits" in report
    assert (output / "卖出方式本金盈亏与仓位.png").is_file()
    trade_file = next((output / "trades").glob("*.json"))
    with trade_file.open("r", encoding="utf-8") as stream:
        trades = json.load(stream)
    trade_file.write_text(json.dumps([*trades, {"date": "2099-01-01"}]), encoding="utf-8")
    damaged = run_script(study, "verify.py", output)
    assert damaged.returncode != 0 and "净值路径以外" in damaged.stderr


def test_changed_frozen_input_is_named_before_index_outputs_are_written(sample_study):
    study, upstream, output = sample_study
    damaged = upstream / "inputs" / "star_3y.csv"
    with damaged.open("ab") as stream:
        stream.write(b"\n")
    proc = run_script(study, "run_exits.py", output)
    assert proc.returncode != 0 and damaged.name in proc.stderr
    assert not output.exists() or not list(output.iterdir())
    assert not (study / "paths").exists()
