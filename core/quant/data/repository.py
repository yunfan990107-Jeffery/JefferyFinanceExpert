"""DuckDB persistence and standard bar assembly for the quant data platform."""

from __future__ import annotations

import datetime as dt
import json
import uuid
from collections.abc import Mapping, Sequence
from datetime import date
from pathlib import Path
from typing import Any

import duckdb
import pandas as pd

from core.quant.contracts import STANDARD_BAR_COLUMNS
from core.quant.data.adjustment import continuous_prices
from core.quant.data.quality import (
    BLOCKER,
    assert_no_blockers,
    check_daily_frame,
)
from core.quant.data.schema import TABLE_COLUMNS, apply_schema
from core.quant.data.universe import (
    entry_eligibility,
    is_mainboard,
    st_intervals,
)
from core.quant.errors import QuantError

_STANDARD_BARS_SQL = """
SELECT
    d.ts_code,
    d.trade_date,
    d.open,
    d.high,
    d.low,
    d.close,
    d.pre_close,
    d.vol,
    d.amount,
    a.adj_factor AS adj_factor,
    b.limit_status AS limit_status,
    l.up_limit AS up_limit,
    l.down_limit AS down_limit,
    EXISTS (
        SELECT 1 FROM raw_suspend s
        WHERE s.ts_code = d.ts_code AND s.trade_date = d.trade_date
    ) AS is_suspended
FROM raw_daily d
LEFT JOIN raw_adj_factor a
    ON a.ts_code = d.ts_code AND a.trade_date = d.trade_date
LEFT JOIN raw_daily_basic b
    ON b.ts_code = d.ts_code AND b.trade_date = d.trade_date
LEFT JOIN raw_stk_limit l
    ON l.ts_code = d.ts_code AND l.trade_date = d.trade_date
WHERE d.trade_date >= ? AND d.trade_date <= ?
{code_filter}
ORDER BY d.trade_date, d.ts_code
"""


def _json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, default=str, ensure_ascii=False)


def _as_dates(series: pd.Series) -> pd.Series:
    if series.empty:
        return series
    first = series.iloc[0]
    if isinstance(first, date) and not isinstance(first, dt.datetime):
        return series
    return series.dt.date


def _date_value(value: Any) -> date | None:
    if value is None or (not isinstance(value, (date, dt.datetime))):
        return None
    if isinstance(value, dt.datetime):
        return value.date()
    return value


def _is_mainboard_member(row: Mapping[str, Any]) -> bool:
    exchange = row.get("exchange")
    market = row.get("market")
    ts_code = row.get("ts_code") or ""
    prefixes = _MAINBOARD_PREFIXES.get(exchange)
    if prefixes is None or market != "主板":
        return False
    return ts_code[:3] in prefixes


class QuantRepository:
    """Single-writer DuckDB gateway for raw market data and run artifacts.

    All table access goes through a fixed whitelist; callers can never pass
    arbitrary identifiers into SQL. Standard bars keep raw prices for fills
    and add continuous (adjusted) prices for indicator math, exactly as the
    Q1 design requires.
    """

    def __init__(self, database: str | Path) -> None:
        self._database = str(database)
        if self._database != ":memory:":
            Path(self._database).parent.mkdir(parents=True, exist_ok=True)
        self._connection = duckdb.connect(self._database)

    @property
    def connection(self) -> duckdb.DuckDBPyConnection:
        return self._connection

    def close(self) -> None:
        self._connection.close()

    def initialize(self) -> None:
        apply_schema(self._connection)

    # ------------------------------------------------------------------
    # Raw data ingestion
    # ------------------------------------------------------------------

    def upsert_frame(self, table: str, frame: pd.DataFrame) -> int:
        columns = TABLE_COLUMNS.get(table)
        if columns is None:
            raise QuantError(
                f"unknown table '{table}': upserts are restricted to the schema whitelist"
            )
        if frame is None or frame.empty:
            return 0
        aligned = frame.reindex(columns=list(columns))
        aligned = aligned.astype(object).where(pd.notna(aligned), None)
        self._connection.register("_upsert_view", aligned)
        column_list = ", ".join(f'"{name}"' for name in columns)
        self._connection.execute(
            f'INSERT OR REPLACE INTO "{table}" ({column_list}) '
            f"SELECT {column_list} FROM _upsert_view"
        )
        self._connection.unregister("_upsert_view")
        return int(len(aligned))

    # ------------------------------------------------------------------
    # Sync bookkeeping
    # ------------------------------------------------------------------

    def begin_sync_run(self, endpoint: str, request: Mapping[str, object]) -> str:
        run_id = uuid.uuid4().hex
        self._connection.execute(
            "INSERT INTO sync_run VALUES (?, ?, ?, ?, NULL, 'running', 0, NULL)",
            [run_id, endpoint, _json(dict(request)), dt.datetime.now()],
        )
        return run_id

    def finish_sync_run(
        self,
        run_id: str,
        status: str,
        row_count: int,
        error: str | None = None,
    ) -> None:
        self._connection.execute(
            "UPDATE sync_run SET finished_at = ?, status = ?, row_count = ?, "
            "error = ? WHERE run_id = ?",
            [dt.datetime.now(), status, int(row_count), error, run_id],
        )

    def data_version(self) -> str:
        row = self._connection.execute(
            "SELECT MAX(trade_date) FROM raw_daily"
        ).fetchone()
        max_date = row[0] if row else None
        if max_date is None:
            return "empty"
        return max_date.strftime("%Y%m%d")

    def mainboard_security_codes(self) -> list[str]:
        master = self._connection.execute(
            "SELECT ts_code, market, exchange FROM security_master"
        ).df()
        return sorted(
            str(row["ts_code"])
            for row in master.to_dict(orient="records")
            if is_mainboard(
                str(row.get("ts_code") or ""),
                row.get("market"),
                row.get("exchange"),
            )
        )

    def load_corporate_actions(
        self, start: date, end: date
    ) -> pd.DataFrame:
        return self._connection.execute(
            "SELECT * FROM raw_dividend WHERE "
            "record_date BETWEEN ? AND ? OR ex_date BETWEEN ? AND ? OR "
            "pay_date BETWEEN ? AND ? OR div_listdate BETWEEN ? AND ? "
            "ORDER BY record_date, ts_code",
            [start, end, start, end, start, end, start, end],
        ).df()

    def completed_partition_dates(self, start: date, end: date) -> set[date]:
        rows = self._connection.execute(
            "SELECT request_json FROM sync_run "
            "WHERE endpoint = 'daily_partition' AND status = 'done'"
        ).fetchall()
        completed: set[date] = set()
        for (payload,) in rows:
            try:
                day = dt.datetime.strptime(
                    json.loads(payload)["trade_date"], "%Y%m%d"
                ).date()
            except (KeyError, ValueError, TypeError):
                continue
            if start <= day <= end:
                completed.add(day)
        return completed

    def completed_dividend_codes(
        self, start: date, end: date
    ) -> set[str]:
        rows = self._connection.execute(
            "SELECT request_json FROM sync_run "
            "WHERE endpoint = 'dividend' AND status = 'done'"
        ).fetchall()
        completed: set[str] = set()
        for (payload,) in rows:
            try:
                request = json.loads(payload)
                if (
                    request.get("start") == start.strftime("%Y%m%d")
                    and request.get("end") == end.strftime("%Y%m%d")
                ):
                    completed.add(str(request["ts_code"]))
            except (KeyError, TypeError, json.JSONDecodeError):
                continue
        return completed

    # ------------------------------------------------------------------
    # Standard bar assembly
    # ------------------------------------------------------------------

    def load_standard_bars(
        self,
        start: date,
        end: date,
        ts_codes: Sequence[str] | None = None,
    ) -> pd.DataFrame:
        params: list[Any] = [start, end]
        code_filter = ""
        if ts_codes is not None:
            if len(ts_codes) == 0:
                return self._empty_standard_bars()
            placeholders = ", ".join("?" for _ in ts_codes)
            code_filter = f"AND d.ts_code IN ({placeholders})"
            params.extend(ts_codes)

        raw = self._connection.execute(
            _STANDARD_BARS_SQL.format(code_filter=code_filter), params
        ).df()
        if raw.empty:
            return self._empty_standard_bars()
        self._quality_gate(raw)
        return self._assemble_standard_bars(raw)

    def load_trade_dates(self, start: date, end: date) -> list[date]:
        rows = self._connection.execute(
            "SELECT cal_date FROM trade_calendar "
            "WHERE exchange = 'SSE' AND is_open = 1 "
            "AND cal_date >= ? AND cal_date <= ? ORDER BY cal_date",
            [start, end],
        ).fetchall()
        return [row[0] for row in rows]

    # ------------------------------------------------------------------
    # Quality issues
    # ------------------------------------------------------------------

    def save_quality_issues(self, issues: Sequence[Mapping[str, object]]) -> None:
        now = dt.datetime.now()
        for issue in issues:
            issue_id = issue.get("issue_id") or uuid.uuid4().hex
            self._connection.execute(
                "INSERT OR REPLACE INTO data_quality_issue VALUES "
                "(?, ?, ?, ?, ?, ?, ?, ?, ?)",
                [
                    str(issue_id),
                    issue.get("severity"),
                    issue.get("rule_name"),
                    issue.get("table_name"),
                    issue.get("ts_code"),
                    issue.get("trade_date"),
                    issue.get("detail"),
                    issue.get("run_id"),
                    now,
                ],
            )

    # ------------------------------------------------------------------
    # Q0 ExperimentStore adaptation (persistence only, no metric math)
    # ------------------------------------------------------------------

    def begin_run(self, metadata: Mapping[str, Any]) -> str:
        run_id = uuid.uuid4().hex
        self._connection.execute(
            "INSERT INTO backtest_run VALUES (?, ?, 'running', ?, NULL, NULL)",
            [run_id, _json(dict(metadata)), dt.datetime.now()],
        )
        return run_id

    def save_trades(
        self, run_id: str, rows: Sequence[Mapping[str, Any]]
    ) -> None:
        payloads = []
        for row in rows:
            if "trade_id" not in row:
                raise QuantError("trade rows require a trade_id")
            payloads.append(
                [run_id, str(row["trade_id"]), _json(dict(row))]
            )
        if payloads:
            self._connection.executemany(
                "INSERT OR REPLACE INTO trade_ledger VALUES (?, ?, ?)", payloads
            )

    def save_equity(
        self, run_id: str, rows: Sequence[Mapping[str, Any]]
    ) -> None:
        payloads = []
        for row in rows:
            if "trade_date" not in row:
                raise QuantError("equity rows require a trade_date")
            payloads.append(
                [run_id, row["trade_date"], _json(dict(row))]
            )
        if payloads:
            self._connection.executemany(
                "INSERT OR REPLACE INTO equity_curve VALUES (?, ?, ?)", payloads
            )

    def save_metrics(self, run_id: str, metrics: Mapping[str, float]) -> None:
        payloads = [
            [run_id, name, float(value)] for name, value in metrics.items()
        ]
        if payloads:
            self._connection.executemany(
                "INSERT OR REPLACE INTO backtest_metric VALUES (?, ?, ?)", payloads
            )

    def finish_run(
        self, run_id: str, status: str, error: str | None = None
    ) -> None:
        self._connection.execute(
            "UPDATE backtest_run SET status = ?, finished_at = ?, error = ? "
            "WHERE run_id = ?",
            [status, dt.datetime.now(), error, run_id],
        )

    # ------------------------------------------------------------------
    # Internals
    # ------------------------------------------------------------------

    @staticmethod
    def _empty_standard_bars() -> pd.DataFrame:
        return pd.DataFrame(columns=list(STANDARD_BAR_COLUMNS))

    @staticmethod
    def _quality_gate(raw: pd.DataFrame) -> None:
        issues = check_daily_frame(raw)
        missing_adj = raw["adj_factor"].isna()
        issues.extend(
            {
                "severity": BLOCKER,
                "rule_name": "missing_adjustment_factor",
                "table_name": "raw_adj_factor",
                "ts_code": row.ts_code,
                "trade_date": row.trade_date,
                "detail": "daily bar has no adj_factor row",
            }
            for row in raw.loc[missing_adj].itertuples(index=False)
        )
        assert_no_blockers(issues)

    def _assemble_standard_bars(self, raw: pd.DataFrame) -> pd.DataFrame:
        bars = pd.DataFrame(index=raw.index)
        bars["ts_code"] = raw["ts_code"]
        bars["trade_date"] = _as_dates(raw["trade_date"])
        for column in ("open", "high", "low", "close", "pre_close"):
            bars[column] = raw[column]
        bars["volume_shares"] = raw["vol"] * 100
        bars["amount_yuan"] = raw["amount"] * 1000
        bars["adj_factor"] = raw["adj_factor"]
        continuous = continuous_prices(raw)
        for column in ("open", "high", "low", "close"):
            bars[f"continuous_{column}"] = continuous[f"continuous_{column}"]
        bars["up_limit"] = raw["up_limit"]
        bars["down_limit"] = raw["down_limit"]
        bars["limit_status"] = raw["limit_status"]

        has_adjustment = raw["adj_factor"].notna()
        has_limit_data = raw["up_limit"].notna() & raw["down_limit"].notna()
        is_suspended = raw["is_suspended"].astype(bool)
        bars["is_suspended"] = is_suspended
        bars["is_tradable"] = (~is_suspended) & has_adjustment & has_limit_data

        intervals = self._load_st_intervals()
        st_flags = self._approximate_st_flags(bars, intervals)
        security_master = self._security_master_by_code()
        bars["is_st_approx"] = st_flags
        bars["is_entry_eligible"] = entry_eligibility(
            bars["ts_code"],
            bars["trade_date"],
            bars["is_tradable"],
            security_master,
            intervals,
        )

        return bars.loc[:, list(STANDARD_BAR_COLUMNS)].reset_index(drop=True)

    @staticmethod
    def _approximate_st_flags(
        bars: pd.DataFrame, intervals: dict[str, list[tuple[date, date]]]
    ) -> pd.Series:
        hits = set()
        for ts_code, trade_day in zip(bars["ts_code"], bars["trade_date"]):
            for start, end in intervals.get(ts_code, ()):
                if start <= trade_day <= end:
                    hits.add((ts_code, trade_day))
                    break
        return pd.Series(
            [
                (code, day) in hits
                for code, day in zip(bars["ts_code"], bars["trade_date"])
            ],
            index=bars.index,
        )

    def _load_st_intervals(self) -> dict[str, list[tuple[date, date]]]:
        changes = self._connection.execute(
            "SELECT ts_code, name, start_date, end_date FROM raw_namechange"
        ).df()
        return st_intervals(changes)

    def _security_master_by_code(self) -> dict[str, dict[str, Any]]:
        master = self._connection.execute(
            "SELECT ts_code, name, market, exchange, list_status, list_date, "
            "delist_date, is_current_st "
            "FROM security_master"
        ).df()
        return {
            str(row["ts_code"]): row
            for row in master.to_dict(orient="records")
        }
