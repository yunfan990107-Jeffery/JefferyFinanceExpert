from __future__ import annotations

from datetime import date, timedelta

import pytest


def _trading_dates(count: int) -> list[date]:
    current = date(2026, 1, 5)
    dates: list[date] = []
    while len(dates) < count:
        if current.weekday() < 5:
            dates.append(current)
        current += timedelta(days=1)
    return dates


@pytest.fixture
def sample_bar_rows() -> list[dict[str, object]]:
    rows: list[dict[str, object]] = []
    codes = ("600000.SH", "000001.SZ", "600519.SH")

    for day_index, trade_date in enumerate(_trading_dates(10)):
        for code_index, ts_code in enumerate(codes):
            close = 10.0 + code_index * 5.0 + day_index * 0.1
            open_price = close - 0.05
            up_limit = round(close * 1.1, 2)
            down_limit = round(close * 0.9, 2)
            limit_status = 0
            is_suspended = False
            is_tradable = True
            is_entry_eligible = True

            if ts_code == "600000.SH" and day_index == 3:
                is_suspended = True
                is_tradable = False
                is_entry_eligible = False
            elif ts_code == "000001.SZ" and day_index == 4:
                open_price = up_limit
                close = up_limit
                limit_status = 3
            elif ts_code == "600519.SH" and day_index == 5:
                open_price = down_limit
                close = down_limit
                limit_status = 6

            rows.append(
                {
                    "ts_code": ts_code,
                    "trade_date": trade_date,
                    "open": open_price,
                    "high": max(open_price, close) + 0.1,
                    "low": min(open_price, close) - 0.1,
                    "close": close,
                    "pre_close": 10.0 + code_index * 5.0 + max(day_index - 1, 0) * 0.1,
                    "volume_shares": 100_000.0 + day_index * 1_000.0,
                    "amount_yuan": 1_000_000.0 + day_index * 10_000.0,
                    "adj_factor": 1.0,
                    "continuous_open": open_price,
                    "continuous_high": max(open_price, close) + 0.1,
                    "continuous_low": min(open_price, close) - 0.1,
                    "continuous_close": close,
                    "up_limit": up_limit,
                    "down_limit": down_limit,
                    "limit_status": limit_status,
                    "is_suspended": is_suspended,
                    "is_st_approx": False,
                    "is_tradable": is_tradable,
                    "is_entry_eligible": is_entry_eligible,
                }
            )

    return rows
