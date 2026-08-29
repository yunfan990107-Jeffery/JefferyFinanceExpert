"""DuckDB schema and idempotent migrations for the quant data platform."""

from __future__ import annotations

import datetime as dt

import duckdb

SCHEMA_VERSION = 2

# Tables that accept upserts of provider frames. This is the fixed whitelist
# used by the repository; callers can never inject arbitrary table names.
TABLE_COLUMNS: dict[str, tuple[str, ...]] = {
    "security_master": (
        "ts_code",
        "symbol",
        "name",
        "market",
        "exchange",
        "list_status",
        "list_date",
        "delist_date",
        "is_current_st",
        "updated_at",
    ),
    "trade_calendar": ("exchange", "cal_date", "is_open", "pretrade_date"),
    "raw_daily": (
        "ts_code",
        "trade_date",
        "open",
        "high",
        "low",
        "close",
        "pre_close",
        "change",
        "pct_chg",
        "vol",
        "amount",
    ),
    "raw_adj_factor": ("ts_code", "trade_date", "adj_factor"),
    "raw_daily_basic": (
        "ts_code",
        "trade_date",
        "close",
        "turnover_rate",
        "turnover_rate_f",
        "volume_ratio",
        "total_share",
        "float_share",
        "free_share",
        "total_mv",
        "circ_mv",
        "limit_status",
    ),
    "raw_stk_limit": ("ts_code", "trade_date", "pre_close", "up_limit", "down_limit"),
    "raw_suspend": ("ts_code", "trade_date", "suspend_timing", "suspend_type"),
    "raw_namechange": (
        "ts_code",
        "name",
        "start_date",
        "end_date",
        "ann_date",
        "change_reason",
    ),
    "raw_dividend": (
        "ts_code",
        "end_date",
        "ann_date",
        "div_proc",
        "stk_div",
        "stk_bo_rate",
        "stk_co_rate",
        "cash_div",
        "cash_div_tax",
        "record_date",
        "ex_date",
        "pay_date",
        "div_listdate",
        "imp_ann_date",
        "base_date",
        "base_share",
    ),
    "raw_index_daily": (
        "ts_code",
        "trade_date",
        "open",
        "high",
        "low",
        "close",
        "pre_close",
        "change",
        "pct_chg",
        "vol",
        "amount",
    ),
}

_CREATE_STATEMENTS: tuple[str, ...] = (
    """
    CREATE TABLE IF NOT EXISTS security_master (
        ts_code VARCHAR PRIMARY KEY,
        symbol VARCHAR,
        name VARCHAR,
        market VARCHAR,
        exchange VARCHAR,
        list_status VARCHAR,
        list_date DATE,
        delist_date DATE,
        is_current_st BOOLEAN,
        updated_at TIMESTAMP
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS trade_calendar (
        exchange VARCHAR,
        cal_date DATE,
        is_open INTEGER,
        pretrade_date DATE,
        PRIMARY KEY (exchange, cal_date)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS raw_daily (
        ts_code VARCHAR,
        trade_date DATE,
        open DOUBLE,
        high DOUBLE,
        low DOUBLE,
        close DOUBLE,
        pre_close DOUBLE,
        "change" DOUBLE,
        pct_chg DOUBLE,
        vol DOUBLE,
        amount DOUBLE,
        PRIMARY KEY (ts_code, trade_date)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS raw_adj_factor (
        ts_code VARCHAR,
        trade_date DATE,
        adj_factor DOUBLE,
        PRIMARY KEY (ts_code, trade_date)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS raw_daily_basic (
        ts_code VARCHAR,
        trade_date DATE,
        close DOUBLE,
        turnover_rate DOUBLE,
        turnover_rate_f DOUBLE,
        volume_ratio DOUBLE,
        total_share DOUBLE,
        float_share DOUBLE,
        free_share DOUBLE,
        total_mv DOUBLE,
        circ_mv DOUBLE,
        limit_status INTEGER,
        PRIMARY KEY (ts_code, trade_date)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS raw_stk_limit (
        ts_code VARCHAR,
        trade_date DATE,
        pre_close DOUBLE,
        up_limit DOUBLE,
        down_limit DOUBLE,
        PRIMARY KEY (ts_code, trade_date)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS raw_suspend (
        ts_code VARCHAR,
        trade_date DATE,
        suspend_timing VARCHAR,
        suspend_type VARCHAR,
        PRIMARY KEY (ts_code, trade_date, suspend_type)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS raw_namechange (
        ts_code VARCHAR,
        name VARCHAR,
        start_date DATE,
        end_date DATE,
        ann_date DATE,
        change_reason VARCHAR,
        PRIMARY KEY (ts_code, start_date, name)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS raw_dividend (
        ts_code VARCHAR,
        end_date DATE,
        ann_date DATE,
        div_proc VARCHAR,
        stk_div DOUBLE,
        stk_bo_rate DOUBLE,
        stk_co_rate DOUBLE,
        cash_div DOUBLE,
        cash_div_tax DOUBLE,
        record_date DATE,
        ex_date DATE,
        pay_date DATE,
        div_listdate DATE,
        imp_ann_date DATE,
        base_date DATE,
        base_share DOUBLE,
        PRIMARY KEY (ts_code, record_date, ex_date)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS raw_index_daily (
        ts_code VARCHAR,
        trade_date DATE,
        open DOUBLE,
        high DOUBLE,
        low DOUBLE,
        close DOUBLE,
        pre_close DOUBLE,
        "change" DOUBLE,
        pct_chg DOUBLE,
        vol DOUBLE,
        amount DOUBLE,
        PRIMARY KEY (ts_code, trade_date)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS sync_run (
        run_id VARCHAR PRIMARY KEY,
        endpoint VARCHAR,
        request_json VARCHAR,
        started_at TIMESTAMP,
        finished_at TIMESTAMP,
        status VARCHAR,
        row_count BIGINT,
        error VARCHAR
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS data_quality_issue (
        issue_id VARCHAR PRIMARY KEY,
        severity VARCHAR,
        rule_name VARCHAR,
        table_name VARCHAR,
        ts_code VARCHAR,
        trade_date DATE,
        detail VARCHAR,
        run_id VARCHAR,
        created_at TIMESTAMP
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS schema_meta (
        schema_version INTEGER,
        applied_at TIMESTAMP
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS backtest_run (
        run_id VARCHAR PRIMARY KEY,
        metadata_json VARCHAR,
        status VARCHAR,
        started_at TIMESTAMP,
        finished_at TIMESTAMP,
        error VARCHAR
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS trade_ledger (
        run_id VARCHAR,
        trade_id VARCHAR,
        payload_json VARCHAR,
        PRIMARY KEY (run_id, trade_id)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS equity_curve (
        run_id VARCHAR,
        trade_date DATE,
        payload_json VARCHAR,
        PRIMARY KEY (run_id, trade_date)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS backtest_metric (
        run_id VARCHAR,
        metric_name VARCHAR,
        value DOUBLE,
        PRIMARY KEY (run_id, metric_name)
    )
    """,
)


def apply_schema(connection: duckdb.DuckDBPyConnection) -> None:
    """Create all tables idempotently and record the schema version."""
    for statement in _CREATE_STATEMENTS:
        connection.execute(statement)
    connection.execute("DELETE FROM schema_meta")
    connection.execute(
        "INSERT INTO schema_meta VALUES (?, ?)",
        [SCHEMA_VERSION, dt.datetime.now()],
    )
