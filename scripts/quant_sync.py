"""Thin CLI entry point for the quant data platform.

This script only parses arguments and dispatches to the data services in
``core.quant.data``. It contains no SQL and no Tushare logic.

Commands:
    init                          create the DuckDB schema
    metadata [--start --end]      sync security master, name changes, calendar
    backfill --start --end        full historical sync (idempotent)
    sync [--end]                  incremental sync after the last backfill
    audit [--start --end]         run quality checks and print issues
    corporate-actions --start --end
                                  sync implemented dividends and stock bonuses
    moneyflow --start --end       sync daily order-size money-flow data
    financial-indicators --start --end
                                  sync announcement-dated financial indicators
    valuation --start --end       sync daily valuation fields
    forecasts --start --end       sync point-in-time earnings forecasts

Example:
    python scripts/quant_sync.py backfill --start 20100101 --end 20260828
"""

from __future__ import annotations

import argparse
import sys
from datetime import date
from pathlib import Path

# Allow `python scripts/quant_sync.py` to resolve the `core` package when the
# script is launched from anywhere, not just the repository root.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

DEFAULT_DB = "data/quant/quant.duckdb"
DEFAULT_START = "20100101"
DEFAULT_START_DATE = date(2010, 1, 1)


def _parse_date(text: str | None, default: date) -> date:
    if text is None:
        return default
    try:
        return date.fromisoformat(
            f"{text[0:4]}-{text[4:6]}-{text[6:8]}"
        )
    except (ValueError, IndexError) as error:
        raise SystemExit(f"invalid date '{text}': expected YYYYMMDD") from error


def _provider():
    from core.quant.data.tushare_provider import TushareProvider

    return TushareProvider(token=None)


def _repository(db_path: str):
    from core.quant.data.repository import QuantRepository

    repository = QuantRepository(db_path)
    repository.initialize()
    return repository


def _service(db_path: str):
    from core.quant.data.sync_service import SyncService

    return SyncService(provider=_provider(), repository=_repository(db_path))


def cmd_init(args) -> None:
    repository = _repository(args.db)
    print(f"schema ready at {args.db}")
    repository.close()


def cmd_metadata(args) -> None:
    service = _service(args.db)
    start = _parse_date(args.start, DEFAULT_START_DATE)
    end = _parse_date(args.end, date.today())
    service.sync_metadata(start, end)
    print(f"metadata synced through {end}")


def cmd_backfill(args) -> None:
    service = _service(args.db)
    start = _parse_date(args.start, DEFAULT_START_DATE)
    end = _parse_date(args.end, date.today())
    service.backfill(start, end)
    print(f"backfilled {start} -> {end}")


def cmd_sync(args) -> None:
    service = _service(args.db)
    end = _parse_date(args.end, date.today())
    service.sync_latest(end)
    print(f"synced through {end}")


def cmd_audit(args) -> None:
    repository = _repository(args.db)
    start = _parse_date(args.start, DEFAULT_START_DATE)
    end = _parse_date(args.end, date.today())
    bars = repository.load_standard_bars(start, end)
    print(f"loaded {len(bars)} standard bars ({start} -> {end})")
    version = repository.data_version()
    print(f"data version: {version}")
    repository.close()


def cmd_corporate_actions(args) -> None:
    service = _service(args.db)
    start = _parse_date(args.start, DEFAULT_START_DATE)
    end = _parse_date(args.end, date.today())
    def progress(index: int, total: int, ts_code: str) -> None:
        if index == 1 or index % 50 == 0 or index == total:
            print(
                f"corporate actions {index}/{total} ({ts_code})",
                flush=True,
            )

    service.sync_corporate_actions(start, end, progress=progress)
    print(f"corporate actions synced {start} -> {end}")


def cmd_moneyflow(args) -> None:
    service = _service(args.db)
    start = _parse_date(args.start, DEFAULT_START_DATE)
    end = _parse_date(args.end, date.today())

    def progress(index: int, total: int, day: date) -> None:
        if index == 1 or index % 25 == 0 or index == total:
            print(f"moneyflow {index}/{total} ({day})", flush=True)

    service.sync_moneyflow(start, end, progress=progress)
    print(f"moneyflow synced {start} -> {end}")


def cmd_financial_indicators(args) -> None:
    service = _service(args.db)
    start = _parse_date(args.start, DEFAULT_START_DATE)
    end = _parse_date(args.end, date.today())

    def progress(index: int, total: int, ts_code: str) -> None:
        if index == 1 or index % 50 == 0 or index == total:
            print(f"financial indicators {index}/{total} ({ts_code})", flush=True)

    service.sync_financial_indicators(start, end, progress=progress)
    print(f"financial indicators synced {start} -> {end}")


def cmd_financial_announcements(args) -> None:
    service = _service(args.db)
    start = _parse_date(args.start, DEFAULT_START_DATE)
    end = _parse_date(args.end, date.today())

    def progress(index: int, total: int, ts_code: str) -> None:
        if index == 1 or index % 100 == 0 or index == total:
            print(f"financial announcements {index}/{total} ({ts_code})", flush=True)

    service.sync_financial_announcements(start, end, progress=progress)
    print(f"financial announcements synced {start} -> {end}")


def cmd_valuation(args) -> None:
    service = _service(args.db)
    start = _parse_date(args.start, DEFAULT_START_DATE)
    end = _parse_date(args.end, date.today())

    def progress(index: int, total: int, day: date) -> None:
        if index == 1 or index % 25 == 0 or index == total:
            print(f"valuation {index}/{total} ({day})", flush=True)

    service.sync_daily_valuation(start, end, progress=progress)
    print(f"valuation synced {start} -> {end}")


def cmd_forecasts(args) -> None:
    service = _service(args.db)
    start = _parse_date(args.start, DEFAULT_START_DATE)
    end = _parse_date(args.end, date.today())

    def progress(index: int, total: int, ts_code: str) -> None:
        if index == 1 or index % 50 == 0 or index == total:
            print(f"forecasts {index}/{total} ({ts_code})", flush=True)

    service.sync_forecasts(start, end, progress=progress)
    print(f"forecasts synced {start} -> {end}")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="quant_sync")
    sub = parser.add_subparsers(dest="command", required=True)

    def add_db(p: argparse.ArgumentParser) -> None:
        p.add_argument("--db", default=DEFAULT_DB)

    def add_range(p: argparse.ArgumentParser, with_end_default: bool = True) -> None:
        p.add_argument("--start", default=DEFAULT_START)
        if with_end_default:
            p.add_argument("--end", default=None)

    p_init = sub.add_parser("init", help="create the DuckDB schema")
    add_db(p_init)
    p_init.set_defaults(func=cmd_init)

    p_metadata = sub.add_parser("metadata", help="sync master, name changes, calendar")
    add_db(p_metadata)
    add_range(p_metadata)
    p_metadata.set_defaults(func=cmd_metadata)

    p_backfill = sub.add_parser("backfill", help="full historical sync")
    add_db(p_backfill)
    add_range(p_backfill)
    p_backfill.set_defaults(func=cmd_backfill)

    p_sync = sub.add_parser("sync", help="incremental sync")
    add_db(p_sync)
    p_sync.add_argument("--end", default=None)
    p_sync.set_defaults(func=cmd_sync)

    p_audit = sub.add_parser("audit", help="quality checks")
    add_db(p_audit)
    add_range(p_audit)
    p_audit.set_defaults(func=cmd_audit)

    p_actions = sub.add_parser(
        "corporate-actions", help="sync implemented dividends and stock bonuses"
    )
    add_db(p_actions)
    add_range(p_actions)
    p_actions.set_defaults(func=cmd_corporate_actions)

    p_moneyflow = sub.add_parser(
        "moneyflow", help="sync daily order-size money-flow data"
    )
    add_db(p_moneyflow)
    add_range(p_moneyflow)
    p_moneyflow.set_defaults(func=cmd_moneyflow)

    p_financial = sub.add_parser(
        "financial-indicators",
        help="backfill financial indicators by report-period range",
    )
    add_db(p_financial)
    add_range(p_financial)
    p_financial.set_defaults(func=cmd_financial_indicators)

    p_announcements = sub.add_parser(
        "financial-announcements",
        help="sync new financial announcements (report periods are fetched with lookback)",
    )
    add_db(p_announcements)
    add_range(p_announcements)
    p_announcements.set_defaults(func=cmd_financial_announcements)

    p_valuation = sub.add_parser(
        "valuation", help="sync daily valuation ratios"
    )
    add_db(p_valuation)
    add_range(p_valuation)
    p_valuation.set_defaults(func=cmd_valuation)

    p_forecasts = sub.add_parser(
        "forecasts", help="sync announcement-dated earnings forecasts"
    )
    add_db(p_forecasts)
    add_range(p_forecasts)
    p_forecasts.set_defaults(func=cmd_forecasts)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    args.func(args)
    return 0


if __name__ == "__main__":
    sys.exit(main())
