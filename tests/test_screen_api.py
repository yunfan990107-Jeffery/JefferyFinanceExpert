import sqlite3

from fastapi.testclient import TestClient

from api.main import app
from test_screen_detail import make_frame


client = TestClient(app)


def test_screen_previews_rejects_more_than_twenty_codes():
    response = client.post(
        "/api/screen/previews",
        json={"codes": [f"{index:06d}" for index in range(21)]},
    )

    assert response.status_code == 422


def test_screen_rejects_retired_rules():
    for rule in ("Tepu", "周线B1"):
        response = client.post("/api/screen", json={"rules": [rule]})

        assert response.status_code == 422


def test_screen_previews_returns_independent_details(monkeypatch):
    monkeypatch.setattr("api.main._load_zg_frame", lambda _code: make_frame())

    response = client.post(
        "/api/screen/previews",
        json={"codes": ["600000", "000001"]},
    )

    assert response.status_code == 200
    payload = response.json()["data"]
    assert set(payload) == {"600000", "000001"}
    assert payload["600000"]["passed_dimensions"] <= 12
    assert payload["000001"]["metrics"]["yellow_line"] is not None


def test_screen_previews_rejects_invalid_stock_code():
    response = client.post(
        "/api/screen/previews",
        json={"codes": ["600000", "bad-code"]},
    )

    assert response.status_code == 422


def test_screen_previews_isolates_one_stock_data_failure(monkeypatch):
    def load_frame(code):
        if code == "000001":
            raise RuntimeError("database row is corrupt")
        return make_frame()

    monkeypatch.setattr("api.main._load_zg_frame", load_frame)

    response = client.post(
        "/api/screen/previews",
        json={"codes": ["600000", "000001"]},
    )

    assert response.status_code == 200
    payload = response.json()["data"]
    assert payload["600000"]["dimensions"]
    assert payload["000001"] == {"code": "000001", "error": "指标数据不足"}


def test_screen_results_include_all_non_st_main_board_stocks_regardless_of_market_cap(
    tmp_path, monkeypatch
):
    db = tmp_path / "screen.sqlite"
    conn = sqlite3.connect(db)
    conn.executescript(
        """
        CREATE TABLE zg_signals (
            code TEXT, rule_name TEXT, score REAL, details TEXT, date TEXT
        );
        CREATE TABLE stock_list (code TEXT, name TEXT, total_mv REAL);
        CREATE TABLE daily_k (
            code TEXT, date TEXT, close REAL, pct_chg REAL, turnover REAL
        );
        CREATE TABLE stock_industry (code TEXT, industry TEXT);
        CREATE TABLE stock_concept (code TEXT, concept_name TEXT);
        """
    )
    samples = [
        ("600000", "浦发银行", 30_000_000_000.0),
        ("000001", "平安银行", 40_000_000_000.0),
        ("600999", "主板小市值", 20_000_000_000.0),
        ("300001", "特锐德", 50_000_000_000.0),
        ("688001", "华兴源创", 50_000_000_000.0),
        ("830001", "北交样本", 50_000_000_000.0),
        ("606001", "非主板前缀", 50_000_000_000.0),
        ("603001", "*ST奥康", 50_000_000_000.0),
    ]
    conn.executemany(
        "INSERT INTO zg_signals VALUES (?, 'B1', 5, '5/5', '2026-08-20')",
        [(code,) for code, _name, _total_mv in samples],
    )
    conn.executemany(
        "INSERT INTO stock_list VALUES (?, ?, ?)",
        [
            (f"sh{code}" if code.startswith("6") else f"sz{code}", name, total_mv)
            for code, name, total_mv in samples
        ],
    )
    conn.executemany(
        "INSERT INTO daily_k VALUES (?, '2026-08-20', 10, 1, 6)",
        [(code,) for code, _name, _total_mv in samples],
    )
    conn.commit()
    conn.close()

    original_connect = sqlite3.connect
    monkeypatch.setattr(
        sqlite3,
        "connect",
        lambda _path, *args, **kwargs: original_connect(db, *args, **kwargs),
    )

    response = client.post("/api/screen", json={"rules": ["B1"]})

    assert response.status_code == 200
    assert {item["code"] for item in response.json()["data"]} == {
        "600000",
        "000001",
        "600999",
    }
