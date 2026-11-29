"""Command-line entry for the quant platform.

    python -m core.quant.cli data init --db PATH
    python -m core.quant.cli data backfill --start YYYYMMDD --end YYYYMMDD
    python -m core.quant.cli data sync [--end YYYYMMDD]
    python -m core.quant.cli data audit --start YYYYMMDD --end YYYYMMDD
    python -m core.quant.cli backtest run --strategy PATH --start YYYYMMDD --end YYYYMMDD
    python -m core.quant.cli optimize stock --code 600519.SH --strategy-space PATH --start YYYYMMDD --end YYYYMMDD
    python -m core.quant.cli experiment show --run-id ID

Exit codes: 0 success; 2 configuration/quality/runtime errors; 1 unexpected
errors. stdout carries JSON; stderr carries a token-free error summary.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import date
from pathlib import Path

from core.quant.config import QuantSettings
from core.quant.errors import QuantError
from core.quant.service import QuantService


def _parse_date(text: str) -> date:
    if len(text) == 10 and text[4] == "-" and text[7] == "-":
        try:
            return date.fromisoformat(text)
        except ValueError as error:
            raise QuantError(
                f"invalid date {text!r}: expected YYYYMMDD or YYYY-MM-DD"
            ) from error
    try:
        return date.fromisoformat(f"{text[0:4]}-{text[4:6]}-{text[6:8]}")
    except (ValueError, IndexError) as error:
        raise QuantError(
            f"invalid date {text!r}: expected YYYYMMDD or YYYY-MM-DD"
        ) from error


def _make_service(args) -> QuantService:
    settings = QuantSettings.from_env()
    if getattr(args, "db", None):
        settings = QuantSettings(
            db_path=Path(args.db),
            runs_path=settings.runs_path,
            tushare_token=settings.tushare_token,
            calls_per_minute=settings.calls_per_minute,
        )
    return QuantService(settings)


def _cmd_data_init(args, service: QuantService) -> dict:
    return dict(service.initialize_data())


def _cmd_data_backfill(args, service: QuantService) -> dict:
    return dict(service.sync_data(_parse_date(args.start), _parse_date(args.end)))


def _cmd_data_sync(args, service: QuantService) -> dict:
    end = _parse_date(args.end) if args.end else None
    return dict(service.sync_data(None, end))


def _cmd_data_audit(args, service: QuantService) -> dict:
    return dict(service.audit_data(_parse_date(args.start), _parse_date(args.end)))


def _cmd_data_sync_industry(args, service: QuantService) -> dict:
    return dict(service.sync_industry_data(src=args.src, level=args.level))


def _cmd_build_context(args, service: QuantService) -> dict:
    return dict(
        service.build_context(
            _parse_date(args.start),
            _parse_date(args.end),
            force=args.force,
        )
    )


def _cmd_research_context(args, service: QuantService) -> dict:
    return dict(
        service.research_context(
            Path(args.strategy),
            _parse_date(args.start),
            _parse_date(args.end),
            Path(args.output),
            bootstrap_samples=int(args.bootstrap_samples),
            seed=int(args.seed),
        )
    )


def _cmd_backtest_run(args, service: QuantService) -> dict:
    strategy = Path(args.strategy)
    start = _parse_date(args.start)
    end = _parse_date(args.end)
    run_id = service.submit_backtest(strategy, start, end)
    service.execute_backtest(run_id, strategy, start, end)
    return dict(service.run_status(run_id))


def _cmd_optimize_stock(args, service: QuantService) -> dict:
    search = Path(args.strategy_space)
    start = _parse_date(args.start)
    end = _parse_date(args.end)
    run_id = service.submit_stock_optimization(args.code, search, start, end)
    service.execute_stock_optimization(run_id, args.code, search, start, end)
    return dict(service.run_status(run_id))


def _cmd_experiment_show(args, service: QuantService) -> dict:
    return dict(service.run_report(args.run_id))


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="core.quant.cli")
    sub = parser.add_subparsers(dest="command", required=True)

    data = sub.add_parser("data", help="数据平台命令")
    data_sub = data.add_subparsers(dest="data_command", required=True)

    p_init = data_sub.add_parser("init", help="初始化 DuckDB schema")
    p_init.add_argument("--db", default=None, help="DuckDB 路径")
    p_init.set_defaults(func=_cmd_data_init)

    p_backfill = data_sub.add_parser("backfill", help="全量/区间回填")
    p_backfill.add_argument("--db", default=None)
    p_backfill.add_argument("--start", required=True)
    p_backfill.add_argument("--end", required=True)
    p_backfill.set_defaults(func=_cmd_data_backfill)

    p_sync = data_sub.add_parser("sync", help="增量同步")
    p_sync.add_argument("--db", default=None)
    p_sync.add_argument("--end", default=None)
    p_sync.set_defaults(func=_cmd_data_sync)

    p_audit = data_sub.add_parser("audit", help="数据质量审计")
    p_audit.add_argument("--db", default=None)
    p_audit.add_argument("--start", required=True)
    p_audit.add_argument("--end", required=True)
    p_audit.set_defaults(func=_cmd_data_audit)

    p_industry = data_sub.add_parser(
        "sync-industry", help="同步申万行业分类与历史成员"
    )
    p_industry.add_argument("--db", default=None)
    p_industry.add_argument("--src", default="SW2021")
    p_industry.add_argument("--level", choices=("L1", "L2", "L3"), default="L1")
    p_industry.set_defaults(func=_cmd_data_sync_industry)

    p_build_context = sub.add_parser("build-context", help="构建市场/行业环境状态缓存")
    p_build_context.add_argument("--db", default=None, help="DuckDB 路径")
    p_build_context.add_argument("--start", required=True, help="开始日期 YYYYMMDD")
    p_build_context.add_argument("--end", required=True, help="结束日期 YYYYMMDD")
    p_build_context.add_argument("--force", action="store_true", help="忽略缓存并重算")
    p_build_context.set_defaults(func=_cmd_build_context)

    p_research_context = sub.add_parser(
        "research-context", help="运行双上五市场/行业环境条件收益研究"
    )
    p_research_context.add_argument("--db", default=None, help="DuckDB 路径")
    p_research_context.add_argument("--strategy", required=True)
    p_research_context.add_argument("--start", required=True)
    p_research_context.add_argument("--end", required=True)
    p_research_context.add_argument("--output", required=True)
    p_research_context.add_argument("--bootstrap-samples", type=int, default=1000)
    p_research_context.add_argument("--seed", type=int, default=7)
    p_research_context.set_defaults(func=_cmd_research_context)

    backtest = sub.add_parser("backtest", help="回测命令")
    backtest_sub = backtest.add_subparsers(dest="backtest_command", required=True)
    p_run = backtest_sub.add_parser("run", help="运行回测")
    p_run.add_argument("--strategy", required=True)
    p_run.add_argument("--start", required=True)
    p_run.add_argument("--end", required=True)
    p_run.set_defaults(func=_cmd_backtest_run)

    optimize = sub.add_parser("optimize", help="寻优命令")
    optimize_sub = optimize.add_subparsers(dest="optimize_command", required=True)
    p_stock = optimize_sub.add_parser("stock", help="单股寻优")
    p_stock.add_argument("--code", required=True)
    p_stock.add_argument("--strategy-space", required=True)
    p_stock.add_argument("--start", required=True)
    p_stock.add_argument("--end", required=True)
    p_stock.set_defaults(func=_cmd_optimize_stock)

    experiment = sub.add_parser("experiment", help="实验命令")
    experiment_sub = experiment.add_subparsers(
        dest="experiment_command", required=True
    )
    p_show = experiment_sub.add_parser("show", help="查看运行报告")
    p_show.add_argument("--run-id", required=True)
    p_show.set_defaults(func=_cmd_experiment_show)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        service = _make_service(args)
        result = args.func(args, service)
    except QuantError as error:
        print(f"error: {error}", file=sys.stderr)
        return 2
    except Exception as error:  # noqa: BLE001 - CLI 兜底，绝不泄露密钥
        print(f"unexpected error: {type(error).__name__}", file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=False, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main())
