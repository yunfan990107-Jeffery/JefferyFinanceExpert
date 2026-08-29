import sqlite3

from scripts import sync_daily


def test_placeholder_quote_bar_is_rejected():
    placeholder = {
        "year": 2026,
        "month": 8,
        "day": 14,
        "open": 52.8,
        "high": 52.8,
        "low": 52.8,
        "close": 52.8,
        "vol": 5.877471754111438e-39,
        "amount": 5.877471754111438e-39,
    }

    assert sync_daily._is_valid_stock_bar(placeholder) is False


def test_real_quote_bar_is_accepted():
    quote = {
        "year": 2026,
        "month": 8,
        "day": 13,
        "open": 52.49,
        "high": 52.98,
        "low": 52.31,
        "close": 52.8,
        "vol": 524006,
        "amount": 2760533760,
    }

    assert sync_daily._is_valid_stock_bar(quote) is True


def test_stock_universe_excludes_unlisted_fund_codes_but_keeps_listed_collision():
    connection = sqlite3.connect(":memory:")
    connection.executescript(
        """
        CREATE TABLE daily_k (code TEXT, date TEXT);
        CREATE TABLE stock_list (code TEXT PRIMARY KEY, name TEXT, total_mv REAL);
        CREATE TABLE portfolio_positions (code TEXT, type TEXT);
        """
    )
    connection.executemany(
        "INSERT INTO daily_k VALUES (?,?)",
        [("002833", "2026-08-13"), ("023059", "2026-08-13"), ("601318", "2026-08-13"), ("515050", "2026-08-13")],
    )
    connection.executemany(
        "INSERT INTO stock_list VALUES (?,?,?)",
        [("sz002833", "弘亚数控", 1), ("sh601318", "中国平安", 1)],
    )
    connection.executemany(
        "INSERT INTO portfolio_positions VALUES (?,?)",
        [("002833", "基金"), ("023059", "基金"), ("515050", "ETF")],
    )

    codes = {code for code, _market in sync_daily._all_stock_codes(connection)}

    assert "002833" in codes
    assert "023059" not in codes
    assert "601318" in codes
    assert "515050" in codes
