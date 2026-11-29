import hashlib
import json
from pathlib import Path
import runpy
import shutil
import subprocess
import sys

import numpy as np
import pandas as pd
import pytest


GOLD = Path(__file__).resolve().parents[1] / "投资管理与规划/研究/黄金周月定投-2026-11-18"


def gold_archive_state(directory):
    return {
        path.name: (path.stat().st_mtime_ns, hashlib.sha256(path.read_bytes()).hexdigest())
        for path in directory.iterdir() if path.is_file()
    }


def test_gold_report_import_preserves_existing_report_and_logs(tmp_path):
    for name in ("make_report.py", "results.json", "回测报告.md", "progress.md", "findings.md", "task_plan.md"):
        shutil.copyfile(GOLD / name, tmp_path / name)
    before = gold_archive_state(tmp_path)
    runpy.run_path(str(tmp_path / "make_report.py"))
    subprocess.run([sys.executable, "-B", str(tmp_path / "make_report.py")], check=True, capture_output=True)
    assert gold_archive_state(tmp_path) == before


@pytest.mark.parametrize("published", [True, False])
def test_gold_legacy_report_requires_frozen_parameters_or_published_report(tmp_path, published):
    for name in ("backtest.py", "make_report.py", "results.json", "progress.md", "findings.md", "task_plan.md"):
        shutil.copyfile(GOLD / name, tmp_path / name)
    if published:
        shutil.copyfile(GOLD / "回测报告.md", tmp_path / "回测报告.md")
    before = gold_archive_state(tmp_path)
    script = runpy.run_path(str(tmp_path / "make_report.py"))
    if published:
        script["main"]()
    else:
        with pytest.raises(ValueError, match="冻结参数"):
            script["main"]()
    assert gold_archive_state(tmp_path) == before


def test_gold_run_writes_six_artifacts_and_reports_its_own_sample(tmp_path):
    study = tmp_path / "研究" / GOLD.name
    study.mkdir(parents=True)
    for name in ("backtest.py", "make_report.py", "回测报告.md", "progress.md"):
        shutil.copyfile(GOLD / name, study / name)
    nav_dir = study.parent / "2026-11-05-配置验证/inputs"
    price_dir = study.parent / "买入执行验证/inputs"
    nav_dir.mkdir(parents=True)
    price_dir.mkdir(parents=True)
    dates = pd.bdate_range("2019-12-02", "2020-03-31")
    date_strings = dates.strftime("%Y%m%d")
    values = np.linspace(10, 8, len(dates))
    pd.DataFrame({"nav_date": date_strings, "ann_date": date_strings, "adj_nav": values}).to_csv(
        nav_dir / "518880_SH_nav.csv", index=False
    )
    pd.DataFrame({"cal_date": date_strings}).to_csv(nav_dir / "trade_calendar.csv", index=False)
    pd.DataFrame({"ts_code": "518880.SH", "trade_date": date_strings, "close": values,
                  "vol": 1000, "adj_factor": 1}).to_csv(price_dir / "场内ETF.csv", index=False)
    before = gold_archive_state(study)
    archived = gold_archive_state(GOLD)
    run_dir = tmp_path / "独立输出"
    run_dir.mkdir()
    module = runpy.run_path(str(study / "backtest.py"))
    assert "STUDY_PARAMETERS" in module
    parameters = {
        **module["STUDY_PARAMETERS"],
        "monthly_budget": 1100.0, "weekday": 3, "main_first": "2020-01", "main_months": 3,
        "long_first": "2020-01", "long_months": 3, "rolling_last": "2020-03",
        "rolling_months": [2], "price_first": "2020-01", "price_months": 3,
        "bonus_first": "2020-01", "bonus_last": "2020-01", "bonus_months": 3,
        "calendar_month_days": [1, 8], "calendar_weekdays": [1, 3],
    }
    module["main"](run_dir, parameters)
    subprocess.run([sys.executable, "-B", str(study / "make_report.py"), "--run-dir", str(run_dir)],
                   check=True, capture_output=True)
    assert {p.name for p in run_dir.iterdir()} == {
        "results.json", "path_monthly.csv", "path_weekly.csv", "rolling_windows.csv",
        "周月定投对比.png", "回测报告.md",
    }
    result = json.loads((run_dir / "results.json").read_text(encoding="utf-8"))
    monthly, weekly = result["main_10y"]
    assert result["parameters"] == parameters
    assert result["checks"]["flat_price_control"] == "passed"
    assert monthly["principal"] == weekly["principal"] == 3300
    assert monthly["terminal"] < weekly["terminal"]
    for row in (monthly, weekly):
        path = pd.read_csv(run_dir / f"path_{row['frequency']}.csv")
        assert path.assets.iloc[-1] == pytest.approx(row["terminal"])
        assert path.external.sum() == row["principal"]
    report = (run_dir / "回测报告.md").read_text(encoding="utf-8")
    for content in ("2020-03-31", "周四", "1,100", "3,300", f"{weekly['terminal']:,.2f}", "scripts.run_study gold"):
        assert content in report
    assert "2026-09-30" not in report
    assert "0/82" not in report
    assert gold_archive_state(study) == before
    assert gold_archive_state(GOLD) == archived
