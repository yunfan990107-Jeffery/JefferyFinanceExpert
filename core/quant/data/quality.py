"""Deterministic data quality rules for raw market data frames."""

from __future__ import annotations

import math
from typing import Any

import numpy as np
import pandas as pd

from core.quant.errors import DataQualityError

BLOCKER = "blocker"
WARNING = "warning"

_PRICE_COLUMNS = ("open", "high", "low", "close")
_NON_CRITICAL_BASIC_FIELDS = (
    "turnover_rate",
    "turnover_rate_f",
    "volume_ratio",
    "total_share",
    "float_share",
    "free_share",
    "total_mv",
    "circ_mv",
)


def _issue(
    severity: str,
    rule_name: str,
    table_name: str,
    ts_code: Any,
    trade_date: Any,
    detail: str,
) -> dict[str, Any]:
    return {
        "severity": severity,
        "rule_name": rule_name,
        "table_name": table_name,
        "ts_code": ts_code,
        "trade_date": trade_date,
        "detail": detail,
    }


def _date_text(value: Any) -> str:
    if hasattr(value, "strftime"):
        return value.strftime("%Y%m%d")
    return str(value)


def _numeric(frame: pd.DataFrame, column: str) -> np.ndarray:
    return pd.to_numeric(frame[column], errors="coerce").to_numpy(dtype=float)


def check_daily_frame(frame: pd.DataFrame) -> list[dict[str, Any]]:
    """Validate raw ``daily`` rows: keys, OHLC sanity and signed volumes."""
    issues: list[dict[str, Any]] = []
    if frame is None or frame.empty:
        return issues

    duplicate_mask = frame.duplicated(subset=["ts_code", "trade_date"], keep=False)
    issues.extend(
        _issue(
            BLOCKER,
            "duplicate_primary_key",
            "raw_daily",
            row.ts_code,
            row.trade_date,
            "duplicate (ts_code, trade_date) row",
        )
        for row in frame.loc[duplicate_mask].itertuples(index=False)
    )

    finite = {
        column: np.isfinite(_numeric(frame, column)) for column in _PRICE_COLUMNS
    }
    for column in _PRICE_COLUMNS:
        for row in frame.loc[~finite[column]].itertuples(index=False):
            issues.append(
                _issue(
                    BLOCKER,
                    "non_finite_price",
                    "raw_daily",
                    row.ts_code,
                    row.trade_date,
                    f"{column} is not a finite number",
                )
            )

    open_price, high, low, close = (
        _numeric(frame, column) for column in ("open", "high", "low", "close")
    )
    all_finite = (
        finite["open"] & finite["high"] & finite["low"] & finite["close"]
    )
    invalid_ohlc = all_finite & (
        (low > np.minimum(open_price, close)) | (high < np.maximum(open_price, close))
    )
    issues.extend(
        _issue(
            BLOCKER,
            "invalid_ohlc",
            "raw_daily",
            row.ts_code,
            row.trade_date,
            f"low/high inconsistent with open={row.open} close={row.close}",
        )
        for row in frame.loc[invalid_ohlc].itertuples(index=False)
    )

    for column, rule_name in (("vol", "negative_volume"), ("amount", "negative_amount")):
        values = _numeric(frame, column)
        negative = np.isfinite(values) & (values < 0)
        issues.extend(
            _issue(
                BLOCKER,
                rule_name,
                "raw_daily",
                row.ts_code,
                row.trade_date,
                f"{column} is negative",
            )
            for row in frame.loc[negative].itertuples(index=False)
        )
    return issues


def check_adjustment_coverage(
    daily_frame: pd.DataFrame, adj_frame: pd.DataFrame
) -> list[dict[str, Any]]:
    """Every daily row inside the window must carry an adjustment factor."""
    issues: list[dict[str, Any]] = []
    if daily_frame is None or daily_frame.empty:
        return issues
    keys: set[tuple[Any, Any]] = set()
    if adj_frame is not None and not adj_frame.empty:
        keys = set(zip(adj_frame["ts_code"], adj_frame["trade_date"]))
    for row in daily_frame.itertuples(index=False):
        if (row.ts_code, row.trade_date) not in keys:
            issues.append(
                _issue(
                    BLOCKER,
                    "missing_adjustment_factor",
                    "raw_adj_factor",
                    row.ts_code,
                    row.trade_date,
                    "daily bar has no adj_factor row",
                )
            )
    return issues


def check_daily_basic_coverage(
    basic_frame: pd.DataFrame,
) -> list[dict[str, Any]]:
    """Missing non-critical ``daily_basic`` fields warn but never block."""
    issues: list[dict[str, Any]] = []
    if basic_frame is None or basic_frame.empty:
        return issues
    for field in _NON_CRITICAL_BASIC_FIELDS:
        if field not in basic_frame.columns:
            mask = pd.Series(True, index=basic_frame.index)
        else:
            mask = pd.to_numeric(basic_frame[field], errors="coerce").isna()
        for row in basic_frame.loc[mask].itertuples(index=False):
            issues.append(
                _issue(
                    WARNING,
                    "missing_daily_basic_field",
                    "raw_daily_basic",
                    row.ts_code,
                    row.trade_date,
                    f"field {field} is missing",
                )
            )
    return issues


def blocking_issues(issues: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [issue for issue in issues if issue.get("severity") == BLOCKER]


def assert_no_blockers(issues: list[dict[str, Any]]) -> None:
    """Raise :class:`DataQualityError` when any blocker-level issue exists."""
    blockers = blocking_issues(issues)
    if not blockers:
        return None
    parts = [
        f"{issue['rule_name']}({issue['ts_code']},{_date_text(issue['trade_date'])})"
        for issue in blockers
    ]
    raise DataQualityError("blocking data quality issues: " + "; ".join(parts))


def _is_finite(value: Any) -> bool:
    if value is None:
        return False
    try:
        if pd.isna(value):
            return False
    except (TypeError, ValueError):
        pass
    return math.isfinite(value) if isinstance(value, (int, float)) else False
