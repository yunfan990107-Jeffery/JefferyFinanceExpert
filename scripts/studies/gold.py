"""Gold weekly versus monthly contributions."""
from core.research_runs import Study
from core.strategy_platform.storage import read_json
from scripts.studies.common import PACKAGES, RESEARCH, ROOT, SHARED_CODE, literal_setting, run_steps


GOLD = RESEARCH / "黄金周月定投-2026-11-18"
STEPS = ("backtest.py", "make_report.py")


def definition():
    source = RESEARCH / "2026-11-05-配置验证/inputs"
    inputs = (source / "518880_SH_nav.csv", source / "trade_calendar.csv",
              RESEARCH / "买入执行验证/inputs/场内ETF.csv")
    return Study("gold", GOLD.name, ROOT, tuple(p.as_posix() for p in inputs),
                 SHARED_CODE + ("scripts/studies/gold.py",) + tuple((GOLD / step).as_posix() for step in STEPS),
                 literal_setting(ROOT / GOLD / "backtest.py", "STUDY_PARAMETERS"),
                 PACKAGES + ("scipy",),
                 ("results.json", "path_monthly.csv", "path_weekly.csv", "rolling_windows.csv",
                  "周月定投对比.png"), "回测报告.md")


def calculate(study, out):
    run_steps(study, out, STEPS)
    checks = read_json(out / "results.json")["checks"]
    if checks["flat_price_control"] != "passed":
        raise ValueError("黄金现金流控制验算失败")
    return {"passed": True, **checks}
