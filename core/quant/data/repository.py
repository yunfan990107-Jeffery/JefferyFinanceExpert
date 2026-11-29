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

_MARKET_STATE_COLUMNS = (
    "trade_date",
    "universe_id",
    "feature_version",
    "data_signature",
    "member_count",
)
_INDUSTRY_STATE_COLUMNS = (
    "trade_date",
    "index_code",
    "universe_id",
    "feature_version",
    "data_signature",
    "member_count",
)


def _json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, default=str, ensure_ascii=False)


def _json_value(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {str(key): _json_value(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_value(item) for item in value]
    if isinstance(value, dt.datetime):
        return value.isoformat()
    if isinstance(value, date):
        return value.isoformat()
    if hasattr(value, "item"):
        try:
            value = value.item()
        except ValueError:
            pass
    try:
        if pd.isna(value):
            return None
    except (TypeError, ValueError):
        pass
    return value


def _state_json(value: Mapping[str, Any]) -> str:
    return json.dumps(
        {str(key): _json_value(item) for key, item in value.items()},
        sort_keys=True,
        ensure_ascii=False,
    )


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

    def __init__(self, database: str | Path, *, read_only: bool = False) -> None:
        self._database = str(database)
        if self._database != ":memory:" and not read_only:
            Path(self._database).parent.mkdir(parents=True, exist_ok=True)
        self._connection = duckdb.connect(self._database, read_only=read_only)

    @property
    def connection(self) -> duckdb.DuckDBPyConnection:
        return self._connection

    def close(self) -> None:
        self._connection.close()

    def load_raw_stock_bars(self, ts_code: str, end: date, limit: int) -> pd.DataFrame:
        """Read the most recent unadjusted daily bars for one stock."""
        return self._connection.execute(
            "SELECT ts_code, trade_date, open, high, low, close, vol, amount "
            "FROM raw_daily WHERE ts_code = ? AND trade_date <= ? "
            "ORDER BY trade_date DESC LIMIT ?",
            [ts_code, end, limit],
        ).fetchdf()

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

    def completed_endpoint_dates(
        self, endpoint: str, start: date, end: date
    ) -> set[date]:
        rows = self._connection.execute(
            "SELECT request_json FROM sync_run "
            "WHERE endpoint = ? AND status = 'done'",
            [endpoint],
        ).fetchall()
        completed: set[date] = set()
        for (payload,) in rows:
            try:
                day = dt.datetime.strptime(
                    json.loads(payload)["trade_date"], "%Y%m%d"
                ).date()
            except (KeyError, ValueError, TypeError, json.JSONDecodeError):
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

    def completed_endpoint_codes(
        self, endpoint: str, start: date, end: date
    ) -> set[str]:
        """Codes fully synchronized for an endpoint and exact date window."""
        rows = self._connection.execute(
            "SELECT request_json FROM sync_run "
            "WHERE endpoint = ? AND status = 'done'",
            [endpoint],
        ).fetchall()
        completed: set[str] = set()
        expected_start = start.strftime("%Y%m%d")
        expected_end = end.strftime("%Y%m%d")
        for (payload,) in rows:
            try:
                request = json.loads(payload)
                if (
                    request.get("start") == expected_start
                    and request.get("end") == expected_end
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

    def load_context_bars(
        self,
        start: date,
        end: date,
        ts_codes: Sequence[str] | None = None,
    ) -> pd.DataFrame:
        bars = self.load_standard_bars(start, end, ts_codes)
        if bars.empty:
            return self._empty_context_bars()

        codes = list(dict.fromkeys(str(code) for code in bars["ts_code"]))
        placeholders = ", ".join("?" for _ in codes)
        params: list[Any] = [start, end, *codes]
        daily_basic = self._connection.execute(
            "SELECT ts_code, trade_date, turnover_rate_f, free_share "
            "FROM raw_daily_basic "
            "WHERE trade_date >= ? AND trade_date <= ? "
            f"AND ts_code IN ({placeholders})",
            params,
        ).df()
        if daily_basic.empty:
            daily_basic = pd.DataFrame(
                columns=["ts_code", "trade_date", "turnover_rate_f", "free_share"]
            )
        else:
            daily_basic["trade_date"] = _as_dates(daily_basic["trade_date"])

        merged = bars.merge(
            daily_basic,
            on=["ts_code", "trade_date"],
            how="left",
            validate="one_to_one",
        )
        columns = [*STANDARD_BAR_COLUMNS, "turnover_rate_f", "free_share"]
        return (
            merged.loc[:, columns]
            .sort_values(["trade_date", "ts_code"], kind="mergesort")
            .reset_index(drop=True)
        )

    def load_trade_dates(self, start: date, end: date) -> list[date]:
        rows = self._connection.execute(
            "SELECT cal_date FROM trade_calendar "
            "WHERE exchange = 'SSE' AND is_open = 1 "
            "AND cal_date >= ? AND cal_date <= ? ORDER BY cal_date",
            [start, end],
        ).fetchall()
        return [row[0] for row in rows]

    def load_industry_membership(self, start: date, end: date) -> pd.DataFrame:
        rows = self._connection.execute(
            """
            SELECT
                c.cal_date AS trade_date,
                m.index_code,
                m.ts_code,
                m.in_date,
                m.out_date,
                m.is_new
            FROM trade_calendar c
            JOIN raw_industry_member m
                ON m.in_date <= c.cal_date
                AND (m.out_date IS NULL OR c.cal_date < m.out_date)
            WHERE c.exchange = 'SSE'
                AND c.is_open = 1
                AND c.cal_date >= ?
                AND c.cal_date <= ?
            ORDER BY c.cal_date, m.ts_code, m.index_code
            """,
            [start, end],
        ).df()
        if rows.empty:
            return pd.DataFrame(
                columns=[
                    "trade_date",
                    "index_code",
                    "ts_code",
                    "in_date",
                    "out_date",
                    "is_new",
                ]
            )
        for column in ("trade_date", "in_date", "out_date"):
            rows[column] = _as_dates(rows[column])
        return rows

    # ------------------------------------------------------------------
    # Derived market and industry state caches
    # ------------------------------------------------------------------

    def save_market_states(self, rows: pd.DataFrame) -> int:
        return self._save_states(
            "market_state_daily",
            rows,
            required_columns=_MARKET_STATE_COLUMNS,
            table_columns=(*_MARKET_STATE_COLUMNS, "payload_json", "quality_json"),
        )

    def save_industry_states(self, rows: pd.DataFrame) -> int:
        return self._save_states(
            "industry_state_daily",
            rows,
            required_columns=_INDUSTRY_STATE_COLUMNS,
            table_columns=(*_INDUSTRY_STATE_COLUMNS, "payload_json", "quality_json"),
        )

    def load_market_states(
        self, start: date, end: date, version: str
    ) -> pd.DataFrame:
        return self._load_states(
            "market_state_daily",
            start,
            end,
            version,
            metadata_columns=_MARKET_STATE_COLUMNS,
            order_by="trade_date, universe_id, feature_version",
        )

    def load_industry_states(
        self, start: date, end: date, version: str
    ) -> pd.DataFrame:
        return self._load_states(
            "industry_state_daily",
            start,
            end,
            version,
            metadata_columns=_INDUSTRY_STATE_COLUMNS,
            order_by="trade_date, index_code, universe_id, feature_version",
        )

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

    def _save_states(
        self,
        table: str,
        rows: pd.DataFrame,
        *,
        required_columns: tuple[str, ...],
        table_columns: tuple[str, ...],
    ) -> int:
        if rows is None or rows.empty:
            return 0
        missing = [column for column in required_columns if column not in rows.columns]
        if missing:
            raise QuantError(
                "missing required columns for state cache: " + ", ".join(missing)
            )
        if rows.loc[:, list(required_columns)].isna().any().any():
            raise QuantError("missing required columns for state cache: null value")

        payload_columns = [
            column
            for column in rows.columns
            if column not in required_columns and not column.startswith("quality_")
        ]
        quality_columns = [
            column
            for column in rows.columns
            if column not in required_columns and column.startswith("quality_")
        ]
        records: list[dict[str, Any]] = []
        for source in rows.to_dict(orient="records"):
            record = {column: source[column] for column in required_columns}
            record["payload_json"] = _state_json(
                {column: source.get(column) for column in payload_columns}
            )
            record["quality_json"] = _state_json(
                {column: source.get(column) for column in quality_columns}
            )
            records.append(record)

        aligned = pd.DataFrame(records, columns=list(table_columns))
        aligned = aligned.astype(object).where(pd.notna(aligned), None)
        self._connection.register("_state_upsert_view", aligned)
        column_list = ", ".join(f'"{name}"' for name in table_columns)
        self._connection.execute(
            f'INSERT OR REPLACE INTO "{table}" ({column_list}) '
            f"SELECT {column_list} FROM _state_upsert_view"
        )
        self._connection.unregister("_state_upsert_view")
        return len(records)

    def _load_states(
        self,
        table: str,
        start: date,
        end: date,
        version: str,
        *,
        metadata_columns: tuple[str, ...],
        order_by: str,
    ) -> pd.DataFrame:
        rows = self._connection.execute(
            f'SELECT * FROM "{table}" '
            "WHERE trade_date >= ? AND trade_date <= ? AND feature_version = ? "
            f"ORDER BY {order_by}",
            [start, end, version],
        ).df()
        if rows.empty:
            return pd.DataFrame(columns=list(metadata_columns))

        expanded: list[dict[str, Any]] = []
        for source in rows.to_dict(orient="records"):
            record = {column: source[column] for column in metadata_columns}
            for json_column in ("payload_json", "quality_json"):
                payload = source.get(json_column)
                if payload:
                    record.update(json.loads(payload))
            expanded.append(record)

        result = pd.DataFrame(expanded)
        result["trade_date"] = _as_dates(result["trade_date"])
        return result

    @staticmethod
    def _empty_standard_bars() -> pd.DataFrame:
        return pd.DataFrame(columns=list(STANDARD_BAR_COLUMNS))

    @staticmethod
    def _empty_context_bars() -> pd.DataFrame:
        return pd.DataFrame(
            columns=[*STANDARD_BAR_COLUMNS, "turnover_rate_f", "free_share"]
        )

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
