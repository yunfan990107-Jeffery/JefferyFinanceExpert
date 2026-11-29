"""Replay the frozen monthly dividend-stock study with isolated output."""
from pathlib import Path

from core.research_runs import Study
from core.strategy_platform.storage import read_json
from scripts.studies.common import RESEARCH, ROOT, SHARED_CODE, literal_setting, run_steps


FOLDER = RESEARCH / "红利30股实测-2026-11-24"
ARCHIVE = Path("data/research_runs") / FOLDER.name / "2026-11-26-baseline-monthly-v1"
WORKER = "managed_baseline.py"
TABLES = ("逐窗.csv", "汇总.csv", "基线分项.csv", "逐笔.parquet")


def definition():
    # The source manifest also names legacy code. Only its twelve market,
    # membership and comparison inputs are frozen data pins for this replay.
    source = ARCHIVE / "manifest.json"
    frozen = {p.replace("\\", "/"): sha for p, sha in read_json(ROOT / source)["sha256"].items()}
    raw = [FOLDER / "universe.csv", FOLDER / "汇总/十年按月逐窗.csv"]
    for code in ("600900.SH", "601398.SH"):
        raw.append(FOLDER / "inputs" / f"{code}.parquet")
        raw.extend(FOLDER / "a/sources" / f"{code}_{suffix}.csv.gz"
                   for suffix in ("warmup", "valuation_2010", "valuation_2019", "dividend"))
    pinned = tuple((p.as_posix(), frozen[p.as_posix()]) for p in raw)

    # Historical imports load these code files even when the replay only uses
    # the A-share valuation and dividend helpers. Keep their real paths intact.
    local = ("baseline_diagnosis.py", "assemble.py", "engine.py", "signals.py", "run.py",
             "long_hold_pairs.py", "ten_year_monthly.py", "a/build_inputs.py", "hk_quotes.py", WORKER)
    upstream = ("买入执行验证/conservative_entries.py", "南方红利低波50对照/compare_etf.py",
                "五年十年资金链测算/逐年起点复算/compare_full.py", "五年十年资金链测算/逐年起点复算/rolling.py",
                "五年十年资金链测算/domestic_replay.py", "五年十年资金链测算/project.py",
                "买入执行验证/entry.py", "买入执行验证/budget_pool.py", "买入执行验证/valuation_timing.py")
    code = ("scripts/studies/dividend_baseline.py", *((FOLDER / p).as_posix() for p in local),
            *((RESEARCH / p).as_posix() for p in upstream))
    parameters = literal_setting(ROOT / FOLDER / WORKER, "REPLAY_PARAMETERS")
    parameters["one_way_cost"] = literal_setting(ROOT / FOLDER / "baseline_diagnosis.py", "FEE")
    parameters["pair_rules"] = literal_setting(ROOT / FOLDER / "baseline_diagnosis.py", "PAIR_RULES")
    return Study("dividend-baseline", FOLDER.name, ROOT, (source.as_posix(), *(p.as_posix() for p in raw)),
                 SHARED_CODE + code, parameters, ("numpy", "pandas", "scipy", "pyarrow", "duckdb", "requests"),
                 (*TABLES, "verification.json"), "月投基线对照.md", pinned)


def calculate(study, out):
    run_steps(study, out, (WORKER,))
    return read_json(out / "verification.json")
