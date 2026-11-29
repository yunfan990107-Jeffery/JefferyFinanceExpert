import json
from pathlib import Path

import pytest

from core.strategy_platform.storage import sha_file
from scripts.run_study import main
from scripts.verify_offline_study import verify_study


ROOT = Path(__file__).resolve().parents[1]
ARCHIVE = ROOT / "data/research_runs/红利30股实测-2026-11-24/2026-11-26-baseline-monthly-v1"


@pytest.mark.skipif(not ARCHIVE.is_dir(), reason="本机缺少冻结的两股月投研究")
def test_managed_replay_preserves_two_stock_archive_and_reuses_verified_results(tmp_path, capfd):
    def cli(*extra):
        assert main(["dividend-baseline", "--output-root", str(tmp_path), *extra]) == 0
        return json.loads(capfd.readouterr().out)

    before = {p.name: (p.stat().st_mtime_ns, sha_file(p)) for p in ARCHIVE.iterdir() if p.is_file()}
    assert cli("--check")["status"] == "missing"
    run = cli()
    assert run["status"] == "complete"
    folder = (ROOT / run["manifest"]).parent
    verification = verify_study("dividend-baseline", folder)
    assert verification["table_rows"] == {"逐窗.csv": 325, "汇总.csv": 50, "基线分项.csv": 8059,
                                          "逐笔.parquet": 20617}
    assert verification["max_abs_table_difference"] < 1e-8
    assert cli("--check")["status"] == "reusable"
    hit = cli()
    assert (hit["run_id"], hit["computed"], hit["new_result_bytes"]) == (run["run_id"], False, 0)
    assert {p.name: (p.stat().st_mtime_ns, sha_file(p)) for p in ARCHIVE.iterdir() if p.is_file()} == before
