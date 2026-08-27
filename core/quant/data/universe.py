"""Current mainboard stock pool and approximate historical ST eligibility.

The pool is deliberately built from *currently listed* securities, which
introduces survivorship bias; every consumer must surface that limitation.
Historical ST states are approximated from ``namechange`` records because
the official daily ST table is not available with the current Tushare tier.
"""

from __future__ import annotations

import datetime as dt
from datetime import date

import pandas as pd

MAINBOARD_PREFIXES: dict[str, tuple[str, ...]] = {
    "SSE": ("600", "601", "603", "605"),
    "SZSE": ("000", "001", "002", "003"),
}

_ST_MARKER = "ST"
_OPEN_ENDED = date(9999, 12, 31)


def is_mainboard(ts_code: str, market: str | None, exchange: str | None) -> bool:
    """A security is mainboard only when market label, exchange and the
    leading code prefix all agree; the prefix check is a defensive guard
    against upstream classification mistakes."""
    prefixes = MAINBOARD_PREFIXES.get(exchange or "")
    if prefixes is None or market != "主板":
        return False
    return (ts_code or "")[:3] in prefixes


def _is_st_name(name: str | None) -> bool:
    return _ST_MARKER in (name or "").upper()


def _to_date(value: object) -> date | None:
    """Normalise date-like values (date, datetime, pandas Timestamp) to date."""
    if value is None or pd.isna(value):
        return None
    if isinstance(value, dt.datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if hasattr(value, "date"):
        return value.date()
    return None


def build_static_pool(security_master: pd.DataFrame) -> pd.DataFrame:
    """Filter the current security master to the tradable candidate pool.

    Rules: listed (``list_status=L``), mainboard, currently non-ST. Market
    capitalisation is intentionally not a filter — it is analysis metadata.
    """
    if security_master is None or security_master.empty:
        return security_master if security_master is not None else pd.DataFrame()

    mask = pd.Series(False, index=security_master.index)
    for index, row in security_master.iterrows():
        mask.loc[index] = (
            row.get("list_status") == "L"
            and not bool(row.get("is_current_st", False))
            and not _is_st_name(row.get("name"))
            and is_mainboard(
                row.get("ts_code"), row.get("market"), row.get("exchange")
            )
        )
    return security_master.loc[mask].copy()


def pool_codes(security_master: pd.DataFrame) -> set[str]:
    """Convenience wrapper returning pool membership as a code set."""
    if security_master is None or security_master.empty:
        return set()
    pool = build_static_pool(security_master)
    return set(pool["ts_code"])


def st_intervals(namechange: pd.DataFrame) -> dict[str, list[tuple[date, date]]]:
    """Map each ts_code to its approximate historical ST name intervals.

    Records whose name contains ``ST`` mark [start_date, end_date] as
    approximately ST. A missing end date is treated as open-ended.
    """
    intervals: dict[str, list[tuple[date, date]]] = {}
    if namechange is None or namechange.empty:
        return intervals
    for row in namechange.itertuples(index=False):
        if not _is_st_name(getattr(row, "name", None)):
            continue
        start = _to_date(getattr(row, "start_date", None))
        end = _to_date(getattr(row, "end_date", None))
        if start is None:
            continue
        if end is None:
            end = _OPEN_ENDED
        intervals.setdefault(row.ts_code, []).append((start, end))
    return intervals


def entry_eligibility(
    ts_codes: pd.Series,
    trade_dates: pd.Series,
    is_tradable: pd.Series,
    pool: set[str],
    intervals: dict[str, list[tuple[date, date]]],
) -> pd.Series:
    """Per-day entry permission: tradable AND in pool AND not approx-ST.

    ``is_tradable`` reflects whether the market can execute a trade at all;
    entry eligibility additionally applies universe restrictions, so a held
    stock that enters an ST interval stays sellable while new entries are
    blocked.
    """
    values = []
    for ts_code, trade_date, tradable in zip(
        ts_codes, trade_dates, is_tradable
    ):
        allowed = bool(tradable) and ts_code in pool
        if allowed:
            for start, end in intervals.get(ts_code, ()):
                if start <= trade_date <= end:
                    allowed = False
                    break
        values.append(allowed)
    return pd.Series(values, index=ts_codes.index)
