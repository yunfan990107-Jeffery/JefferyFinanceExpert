"""Index exit mechanisms on the upstream frozen price and valuation series."""
from core.research_runs import Study
from core.strategy_platform.storage import read_json
from scripts.studies.common import PACKAGES, RESEARCH, ROOT, SHARED_CODE, literal_setting, run_steps


EXITS = RESEARCH / "卖出机制对比-2026-11-23"
UPSTREAM = RESEARCH / "递增分批与资金节流-2026-11-22"
STEPS = ("run_exits.py", "analyze.py", "verify.py", "report.py")


def definition():
    source_manifest = UPSTREAM / "data_manifest.json"
    rows = read_json(ROOT / source_manifest)
    groups = {row["group"] for row in rows}
    expected = {f"{idx}_{years}y" for idx in ("300", "chinext", "1000") for years in (5, 10)}
    if len(rows) != len(groups) or groups != expected | {"star_3y", "star_5y"}:
        raise ValueError("上游输入组与指数研究范围不符")
    inputs = [source_manifest, *(UPSTREAM / "inputs" / f"{g}.csv" for g in sorted(groups))]
    pinned = tuple(((UPSTREAM / "inputs" / f"{row['group']}.csv").as_posix(), row["sha256"])
                   for row in rows)
    code = [*(EXITS / step for step in STEPS), EXITS / "exit_engine.py", UPSTREAM / "adaptive.py"]
    required = ("data_manifest.json", "details.json", "verification.json", "parameters.csv",
                "summary.csv", "forward_test.csv", "train_selection.csv", "annual_restarts.csv",
                "sensitivity.csv", "same_start_5v10.csv", "cohort_summary.csv",
                "forward_comparison.csv", "holding_summary.csv", "cycles.csv", "peak_diagnostic.csv",
                "卖出方式本金盈亏与仓位.png", *(f"grids/{g}.csv" for g in sorted(groups)))
    # The executable grid is emitted in parameters.csv; its code and selected windows enter the identity.
    account = literal_setting(ROOT / EXITS / "exit_engine.py", "ACCOUNT")
    params = dict(**account, groups=sorted(groups), external_flows=0,
                  verification_seed=literal_setting(ROOT / EXITS / "verify.py", "VALIDATION_SEED"),
                  parameter_grid="run_exits.grid", defaults="exit_engine.config",
                  date_ranges="data_manifest.json", validation="verify.py")
    return Study("index-exits", EXITS.name, ROOT, tuple(p.as_posix() for p in inputs),
                 SHARED_CODE + ("scripts/studies/index_exits.py",) + tuple(p.as_posix() for p in code),
                 params, PACKAGES, required, "研究报告.md", pinned)


def calculate(study, out):
    run_steps(study, out, STEPS)
    checks = read_json(out / "verification.json")
    tags = set(read_json(out / "details.json"))
    if not tags or checks["paths"] != len(tags):
        raise ValueError("指数路径数量与验算记录不符")
    for dirname, suffix in (("paths", ".csv"), ("trades", ".json")):
        if {p.name for p in (out / dirname).iterdir()} != {tag + suffix for tag in tags}:
            raise ValueError(f"{dirname} 文件与明细标签不符")
    if (out / "inputs").exists():
        raise ValueError("本次运行出现重复输入目录")
    return checks
