"""Dashboard browsing reads local records without starting collection or research."""
import importlib
import json
import sqlite3

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient


@pytest.fixture
def cached_db(tmp_path):
    database = tmp_path / "market.sqlite"
    with sqlite3.connect(database) as connection:
        connection.executescript("""
            CREATE TABLE daily_k (code TEXT, date TEXT, open REAL, high REAL,
                low REAL, close REAL, volume REAL);
            CREATE TABLE intelligence_news_items (fingerprint TEXT, title TEXT,
                summary TEXT, source TEXT, published_at TEXT, url TEXT,
                payload TEXT, fetched_at TEXT);
        """)
        connection.executemany("INSERT INTO daily_k VALUES (?,?,?,?,?,?,?)", [
            ("000001", "2026-11-12", 99, 101, 98, 100, 1000),
            ("000001", "2026-11-13", 100, 104, 99, 102, 1200),
        ])
        connection.execute("INSERT INTO intelligence_news_items VALUES (?,?,?,?,?,?,?,?)", (
            "a", "已存政策新闻", "正文摘要", "公开来源", "2026-11-12T09:00:00+08:00",
            "https://example.com/news", json.dumps({"grade": "必读"}), "2026-11-12T10:00:00+08:00",
        ))
    return database


def test_cached_news_reads_rows_without_mutating_database(cached_db):
    dashboard = importlib.import_module("core.dashboard")
    before = cached_db.read_bytes()
    result = dashboard.read_cached_news(cached_db)
    assert result["status"] == "cached"
    assert result["items"][0]["title"] == "已存政策新闻"
    assert result["items"][0]["grade"] == "必读"
    assert result["items"][0]["published_at"] == "2026-11-12T09:00:00+08:00"
    assert result["items"][0]["fetched_at"] == "2026-11-12T10:00:00+08:00"
    assert result["checked_at"] != result["items"][0]["fetched_at"]
    assert cached_db.read_bytes() == before


def test_cached_indices_keep_real_quote_date_separate_from_checked_at(cached_db):
    dashboard = importlib.import_module("core.dashboard")
    result = dashboard.read_indices(cached_db)
    assert result["status"] == "cached"
    assert result["source"] == "daily_k"
    assert result["items"] == [{
        "code": "000001", "name": "上证指数", "market": "A股", "close": 102,
        "change_pct": 2, "quote_date": "2026-11-13",
    }]
    assert result["checked_at"][:10] != result["items"][0]["quote_date"]


def test_kline_is_cached_and_chronological(cached_db):
    dashboard = importlib.import_module("core.dashboard")
    result = dashboard.read_kline(cached_db, "000001", limit=1)
    assert result["status"] == "cached"
    assert result["items"] == [{"date": "2026-11-13", "open": 100, "high": 104,
                                "low": 99, "close": 102, "volume": 1200}]


def test_unavailable_database_is_not_created(tmp_path):
    dashboard = importlib.import_module("core.dashboard")
    missing = tmp_path / "not-created.sqlite"
    for result in (dashboard.read_cached_news(missing), dashboard.read_indices(missing)):
        assert result["status"] == "unavailable"
        assert result["items"] == []
    assert not missing.exists()


def test_missing_table_empty_table_and_corrupt_database_are_distinct(tmp_path):
    dashboard = importlib.import_module("core.dashboard")
    database = tmp_path / "partial.sqlite"
    with sqlite3.connect(database) as connection:
        connection.execute("CREATE TABLE daily_k (code TEXT, date TEXT, close REAL)")
    assert dashboard.read_cached_news(database)["status"] == "unavailable"
    assert dashboard.read_indices(database)["status"] == "empty"
    corrupt = tmp_path / "corrupt.sqlite"
    corrupt.write_text("not sqlite")
    result = dashboard.read_indices(corrupt)
    assert result["status"] == "error"
    assert result["items"] == []


def test_dashboard_endpoints_cannot_import_model_fetch_or_external_write_modules(cached_db, monkeypatch):
    original_import = __import__

    def guarded_import(name, *args, **kwargs):
        assert name not in {"core.intel", "core.feishu_client", "core.data_fetcher",
                            "core.intelligence_service", "openai", "requests", "akshare"}
        return original_import(name, *args, **kwargs)

    monkeypatch.setattr("builtins.__import__", guarded_import)
    api = importlib.import_module("api.dashboard")
    app = FastAPI()
    app.include_router(api.router)
    app.dependency_overrides[api.get_database] = lambda: cached_db
    before = cached_db.read_bytes()
    with TestClient(app) as client:
        for path in ("/api/dashboard/news", "/api/dashboard/indices", "/api/dashboard/kline/000001"):
            response = client.get(path)
            assert response.status_code == 200
            assert response.json()["data"]["status"] == "cached"
        assert client.get("/api/dashboard/news?limit=99999").status_code == 422
    assert cached_db.read_bytes() == before


def test_database_connections_enforce_sqlite_read_only(cached_db, monkeypatch):
    dashboard = importlib.import_module("core.dashboard")
    connect = sqlite3.connect
    calls = []

    def connect_readonly(database, **kwargs):
        assert database.endswith("?mode=ro")
        assert kwargs["uri"] is True
        connection = connect(database, **kwargs)
        with pytest.raises(sqlite3.OperationalError, match="readonly"):
            connection.execute("CREATE TABLE should_never_exist (id INTEGER)")
        calls.append(database)
        return connection

    monkeypatch.setattr(dashboard.sqlite3, "connect", connect_readonly)
    assert dashboard.read_cached_news(cached_db)["status"] == "cached"
    assert dashboard.read_indices(cached_db)["status"] == "cached"
    assert len(calls) == 2
