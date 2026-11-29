"""复算全组合对照、核查收益拖累归因或显式选择研究页版本。"""
import argparse
import hashlib
import json
from pathlib import Path
import sys

from core import long_term_research as page
from core.research_runs import Study, run_study


DRAG = "收益拖累归因结果.json"
REPORT = "复算摘要.md"


def study_definition(engine, rolling, mainland, source_path):
    root = page.ROOT
    source = page.SOURCE
    inputs = [source / "inputs" / name for name in (
        "QQQ.json", "IVV.json", "IAU.json", "VYM.json", "SCHD.json",
        "Fed_H10_CNY.html", "CPI_2010_2014.csv")]
    inputs.extend([rolling.FIRST / "inputs/cn_cpi.csv", rolling.DIVIDENDS_SOURCE, rolling.STRATEGY_SOURCE])
    execution = source.parent.parent / "买入执行验证"
    code = [source / "compare_full.py", source / "rolling.py", source.parent / "project.py",
            source.parent / "domestic_replay.py", execution / "entry.py", execution / "budget_pool.py",
            execution / "valuation_timing.py", Path(__file__).resolve(),
            root / "core/long_term_research.py", root / "core/research_runs.py",
            root / "core/strategy_platform/storage.py", root / "core/strategy_platform/locking.py"]
    # Bind the exact ordered DuckDB projection used for this replay, including
    # dates with no executable quote. Unrelated market data are outside its identity.
    calendar, quotes = mainland
    daily = quotes.reindex(calendar)
    csv = daily.to_csv(date_format="%Y-%m-%d", float_format="%.17g", lineterminator="\n")
    params = {
        "mainland": {"database": "data/quant/quant.duckdb", "tables": ["trade_calendar", "raw_daily"],
                     "tickers": list(rolling.STOCK_CODES), "first": str(calendar[0].date()),
                     "last": str(calendar[-1].date()), "sessions": len(daily),
                     "calendar_and_close_sha256": hashlib.sha256(csv.encode()).hexdigest()},
        "initial_cny": engine.INITIAL, "monthly_cny": 20_000, "february_bonus_cny": 300_000,
        "annual_contribution_growth": 0.1, "cash_annual": engine.CASH_RATE, "buy_fee": engine.FEE,
        "target": dict(zip(engine.ASSETS, engine.TARGET.tolist())),
    }
    key, result = page.KEY, page.RESULT
    if source_path is not None:
        key, result = "portfolio-drag", DRAG
        inputs.append(source_path)
        code.append(source / "analyze_drag.py")
        params["transfer_weight"] = 0.02

    def relative(path):
        return path.relative_to(root).as_posix() if path.is_relative_to(root) else path.as_posix()

    return Study(key, source.name, root, tuple(map(relative, inputs)), tuple(map(relative, code)),
                 params, ("numpy", "pandas", "duckdb"), (result,), REPORT)


def run(args):
    if not __debug__:
        raise ValueError("组合引擎使用现金流断言，请移除 Python 的 -O 选项再运行")
    sys.path.insert(0, str(page.SOURCE))
    import compare_full as engine
    import rolling

    source_path = None
    source = None
    if args.command == "attribute":
        source_path, _, source = page.verified_source(args.output_root, args.source_run)
    mainland = rolling.mainland_inputs()
    study = study_definition(engine, rolling, mainland, source_path)
    command = ["python", "-B", "-m", "scripts.portfolio_research", args.command]
    if source_path is not None:
        command += ["--source-run", args.source_run]
    if args.output_root != page.OUTPUT_ROOT:
        command += ["--output-root", str(args.output_root)]

    def compute(stage):
        market = engine.prepare(mainland)
        if source is None:
            result = engine.compare(market)
            checks = page.validate_comparison(result)
            name = page.RESULT
            detail = f"复核 {checks['windows']} 个独立窗口、{checks['scenarios']} 组结果的本金、期末资产与收益归因。"
        else:
            from analyze_drag import attribute

            result = attribute(market, source["windows"])
            name = DRAG
            checks = {"passed": True, "source_run": args.source_run,
                      "window_counts": {k: len(v) for k, v in result["windows"].items()}}
            detail = f"对照版本 `{args.source_run}`。已逐窗口重放基线，并核对各资产的本金和收益归因。"
        (stage / name).write_text(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False),
                                  encoding="utf-8")
        (stage / REPORT).write_text(
            f"# {name.removesuffix('结果.json')}复算\n\n{detail}\n\n"
            f"[结果明细]({name}) · [输入版本、复算命令及文件校验](manifest.json)\n", encoding="utf-8")
        return checks

    return run_study(study, args.output_root, compute, check=args.check, command=command)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    compare = sub.add_parser("run", help="运行全组合对照")
    drag = sub.add_parser("attribute", help="重放并复核收益拖累归因")
    select = sub.add_parser("publish", help="校验后将研究页切换至指定版本")
    select.add_argument("run_id", help="经确认的全组合运行 ID，或 archive 回到历史归档")
    drag.add_argument("--source-run", default="archive", help="归因采用的全组合运行 ID，默认用原历史归档")
    for subparser in (compare, drag, select):
        subparser.add_argument("--output-root", type=Path, default=page.OUTPUT_ROOT)
    for subparser in (compare, drag):
        subparser.add_argument("--check", action="store_true", help="只读检查是否已有同版本结果")
    args = parser.parse_args(argv)
    args.output_root = args.output_root.resolve()
    try:
        if args.command == "publish":
            result = {"status": "published", **page.publish(args.output_root, args.run_id)}
        else:
            result = run(args)
    except (OSError, ValueError, KeyError, TypeError, IndexError) as error:
        result = {"status": "failed", "reason": str(error)}
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 2 if result["status"] in ("failed", "invalid", "busy") else 0


if __name__ == "__main__":
    sys.exit(main())
