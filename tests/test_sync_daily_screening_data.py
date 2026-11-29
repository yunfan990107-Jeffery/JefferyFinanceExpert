import sqlite3
from collections import OrderedDict
from datetime import date

from scripts import sync_daily


class FakeTdxApi:
    def __init__(self):
        self.requested_count = None

    def get_security_bars(self, _category, _market, _code, _start, count):
        self.requested_count = count
        return [
            OrderedDict(
                open=10.0 + index,
                close=10.0 + index,
                high=10.2 + index,
                low=9.8 + index,
                vol=1_000.0 + index * 100,
                amount=10_000.0,
                year=2026,
                month=8,
                day=1 + index,
            )
            for index in range(count)
        ]

    def get_finance_info(self, _market, _code):
        return {"liutongguben": 10_000_000.0, "zongguben": 3_000_000_000.0}


def test_daily_k_download_backfills_screening_fields(monkeypatch):
    api = FakeTdxApi()
    monkeypatch.setattr(sync_daily, "_tdx_connect", lambda: api)

    rows = sync_daily._download_one_stock("600000", 1, days=2)

    assert api.requested_count == 11
    assert len(rows) == 11
    assert rows[0][8] is None
    assert rows[-1][8] == 5.263157894736842
    assert rows[-1][9] == 2.0


def test_signal_sync_visits_all_non_st_main_board_stocks_regardless_of_market_cap(
    monkeypatch,
):
    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE daily_k (code TEXT)")
    conn.execute("CREATE TABLE stock_list (code TEXT, name TEXT, total_mv REAL)")
    samples = [
        ("600000", "浦发银行", 30_000_000_000.0),
        ("000001", "平安银行", 40_000_000_000.0),
        ("600999", "主板小市值", 20_000_000_000.0),
        ("300001", "特锐德", 50_000_000_000.0),
        ("688001", "华兴源创", 50_000_000_000.0),
        ("603001", "*ST奥康", 50_000_000_000.0),
    ]
    conn.executemany("INSERT INTO daily_k VALUES (?)", [(code,) for code, _, _ in samples])
    conn.executemany("INSERT INTO stock_list VALUES (?, ?, ?)", samples)
    conn.execute(
        "CREATE TABLE zg_signals ("
        "code TEXT, rule_name TEXT, score REAL, details TEXT, date TEXT, "
        "PRIMARY KEY (code, rule_name, date))"
    )
    conn.execute(
        "INSERT INTO zg_signals VALUES ('300001', 'B1', 5, '5/5', ?)",
        (date.today().isoformat(),),
    )

    visited = []

    def load_frame(code):
        visited.append(code)
        return None

    monkeypatch.setattr("core.zg_screen._load_klines", load_frame)

    sync_daily.sync_zg_signals(conn)

    assert visited == ["000001", "600000", "600999"]
    assert conn.execute("SELECT COUNT(*) FROM zg_signals").fetchone()[0] == 0


def test_market_cap_download_uses_latest_price_and_total_shares(monkeypatch):
    api = FakeTdxApi()
    monkeypatch.setattr(sync_daily, "_tdx_connect", lambda: api)

    market_cap = sync_daily._download_market_cap("600000", 1)

    assert market_cap == 30_000_000_000.0


def test_market_cap_sync_only_updates_non_st_main_board(monkeypatch):
    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE stock_list (code TEXT, name TEXT, total_mv REAL)")
    samples = [
        ("sh600000", "浦发银行", 0.0),
        ("sz000001", "平安银行", 0.0),
        ("sz300001", "特锐德", 0.0),
        ("sh603001", "*ST奥康", 0.0),
    ]
    conn.executemany("INSERT INTO stock_list VALUES (?, ?, ?)", samples)
    monkeypatch.setattr(
        sync_daily,
        "_download_market_cap",
        lambda code, _market: {"600000": 30_000_000_000.0, "000001": 40_000_000_000.0}[code],
    )

    updated = sync_daily.sync_stock_market_caps(conn, workers=1)

    values = dict(conn.execute("SELECT code, total_mv FROM stock_list").fetchall())
    assert updated == 2
    assert values == {
        "sh600000": 30_000_000_000.0,
        "sz000001": 40_000_000_000.0,
        "sz300001": 0.0,
        "sh603001": 0.0,
    }
