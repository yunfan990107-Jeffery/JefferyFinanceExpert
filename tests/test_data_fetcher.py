"""data_fetcher 单元测试 —— 以 mock 为主（网络不可靠环境）。

测试缓存读写、接口契约、降级逻辑。
"""
from __future__ import annotations
import sqlite3
from datetime import date
from pathlib import Path

import pytest
import pandas as pd

# 确保 data 目录存在
CACHE_DIR = Path(__file__).resolve().parent.parent / "data"
CACHE_DB = CACHE_DIR / "market_data.sqlite"


@pytest.fixture(autouse=True)
def clean_cache():
    """每个测试前清空缓存表（保留表结构）。"""
    if CACHE_DB.exists():
        conn = sqlite3.connect(str(CACHE_DB))
        conn.executescript(
            "DELETE FROM price_cache; DELETE FROM kline_cache; "
            "DELETE FROM fundamentals_cache; DELETE FROM news_cache;"
        )
        conn.commit()
        conn.close()
    yield


class TestPriceCache:
    def test_cache_write_and_read(self):
        """写入缓存后应能在当日读回。"""
        from core.data_fetcher import _get_conn, _init_cache_tables
        _init_cache_tables()
        today = date.today().isoformat()
        conn = _get_conn()
        conn.execute(
            "INSERT OR REPLACE INTO price_cache VALUES (?,?,?,?,?,?)",
            ("000001", 12.5, 5.2, 0.8, "平安银行", today),
        )
        conn.commit()
        conn.close()

        # 模拟 get_price 走缓存路径（通过直接查 DB 验证）
        conn2 = _get_conn()
        row = conn2.execute(
            "SELECT * FROM price_cache WHERE code=? AND updated=?", ("000001", today)
        ).fetchone()
        conn2.close()
        assert row is not None
        assert row["price"] == 12.5
        assert row["name"] == "平安银行"

    def test_cache_expiry(self):
        """非当日缓存不应命中。"""
        from core.data_fetcher import _get_conn
        yesterday = (date.today().replace(day=date.today().day - 1)
                     if date.today().day > 1 else date.today()).isoformat()
        conn = _get_conn()
        conn.execute(
            "INSERT OR REPLACE INTO price_cache VALUES (?,?,?,?,?,?)",
            ("000001", 10.0, None, None, "旧数据", yesterday),
        )
        conn.commit()
        conn.close()

        today = date.today().isoformat()
        conn2 = _get_conn()
        row = conn2.execute(
            "SELECT * FROM price_cache WHERE code=? AND updated=?", ("000001", today)
        ).fetchone()
        conn2.close()
        assert row is None  # 旧日期不应命中


class TestKlineCache:
    def test_kline_write_and_read(self):
        from core.data_fetcher import _get_conn, _init_cache_tables
        _init_cache_tables()
        conn = _get_conn()
        conn.execute(
            "INSERT OR REPLACE INTO kline_cache VALUES (?,?,?,?,?,?,?)",
            ("000001", "2026-06-20", 12.0, 12.5, 11.8, 12.3, 1000000),
        )
        conn.commit()
        conn.close()

        conn2 = _get_conn()
        rows = conn2.execute(
            "SELECT * FROM kline_cache WHERE code=? ORDER BY date", ("000001",)
        ).fetchall()
        conn2.close()
        assert len(rows) == 1
        assert rows[0]["close"] == 12.3


class TestInterfaceContract:
    """验证所有公开函数签名与任务卡一致。"""
    import inspect
    from core import data_fetcher as df

    def test_get_price_signature(self):
        sig = str(self.inspect.signature(self.df.get_price))
        assert "code" in sig

    def test_get_kline_signature(self):
        sig = str(self.inspect.signature(self.df.get_kline))
        assert "code" in sig and "days" in sig

    def test_get_fundamentals_signature(self):
        sig = str(self.inspect.signature(self.df.get_fundamentals))
        assert "code" in sig

    def test_get_financial_history_signature(self):
        sig = str(self.inspect.signature(self.df.get_financial_history))
        assert "code" in sig and "periods" in sig

    def test_get_news_signature(self):
        sig = str(self.inspect.signature(self.df.get_news))
        assert "keyword" in sig and "limit" in sig

    def test_get_price_returns_dict(self):
        """即使 akshare 不可用，也应返回 dict 而非抛异常。"""
        result = self.df.get_price("000001")
        assert isinstance(result, dict)
        assert "code" in result

    def test_get_kline_returns_list(self):
        result = self.df.get_kline("000001", days=10)
        assert isinstance(result, list)

    def test_get_fundamentals_returns_dict(self):
        result = self.df.get_fundamentals("000001")
        assert isinstance(result, dict)
        assert "indicators" in result

    def test_get_news_returns_list(self):
        result = self.df.get_news("茅台", limit=5)
        assert isinstance(result, list)


class TestFinancialHistory:
    @staticmethod
    def _install_frame(monkeypatch, frame):
        from core import data_fetcher

        class FakeAk:
            @staticmethod
            def stock_financial_indicators_ths(*, symbol):
                assert symbol == "600000"
                return frame

        monkeypatch.setattr(data_fetcher, "_get_ak", lambda: FakeAk())
        return data_fetcher

    def test_returns_most_recent_periods_first_and_truncates(self, monkeypatch):
        dates = pd.date_range("2023-03-31", periods=14, freq="QE")
        frame = pd.DataFrame(
            {
                "报告期": dates.astype(str),
                "净资产收益率": list(range(14)),
                "净利润率": [20.0] * 14,
                "资产负债率": [40.0] * 14,
                "营业总收入": [100.0] * 14,
                "归母净利润": [10.0] * 14,
            }
        )
        data_fetcher = self._install_frame(monkeypatch, frame.sample(frac=1, random_state=7))

        result = data_fetcher.get_financial_history("600000", periods=12)

        assert result["as_of"] == "2026-06-30"
        assert len(result["periods"]) == 12
        assert [row["period"] for row in result["periods"][:2]] == [
            "2026-06-30",
            "2026-03-31",
        ]
        assert result["periods"][0] == {
            "period": "2026-06-30",
            "roe": 13,
            "net_margin": 20.0,
            "debt_ratio": 40.0,
            "revenue": 100.0,
            "net_profit": 10.0,
        }

    @pytest.mark.parametrize("period_source", ["报告期", "报告日期", "日期", "index"])
    def test_report_period_source_fallbacks(self, monkeypatch, period_source):
        values = {
            "净资产收益率": [8.0, 9.0],
            "净利润率": [10.0, 11.0],
            "资产负债率": [30.0, 31.0],
            "营业总收入": [80.0, 90.0],
            "归母净利润": [8.0, 9.0],
        }
        if period_source == "index":
            frame = pd.DataFrame(values, index=["2025-12-31", "2026-03-31"])
        else:
            values[period_source] = ["2025-12-31", "2026-03-31"]
            frame = pd.DataFrame(values)
        data_fetcher = self._install_frame(monkeypatch, frame)

        result = data_fetcher.get_financial_history("600000")

        assert result["as_of"] == "2026-03-31"
        assert [row["period"] for row in result["periods"]] == [
            "2026-03-31",
            "2025-12-31",
        ]

    def test_missing_report_period_does_not_fabricate_date(self, monkeypatch):
        frame = pd.DataFrame({"净资产收益率": [8.0], "归母净利润": [9.0]})
        data_fetcher = self._install_frame(monkeypatch, frame)

        result = data_fetcher.get_financial_history("600000")

        assert result["as_of"] == ""
        assert result["periods"][0]["period"] == ""

    def test_numeric_index_does_not_fabricate_epoch_date(self, monkeypatch):
        frame = pd.DataFrame(
            {"净资产收益率": [8.0], "归母净利润": [9.0]},
            index=[7],
        )
        data_fetcher = self._install_frame(monkeypatch, frame)

        result = data_fetcher.get_financial_history("600000")

        assert result["as_of"] == ""
        assert result["periods"][0]["period"] == ""

    def test_blank_preferred_column_falls_back_to_next_column(self, monkeypatch):
        frame = pd.DataFrame(
            {
                "报告期": ["", "  "],
                "报告日期": ["2025-12-31", "2026-03-31"],
                "净资产收益率": [8.0, 9.0],
            }
        )
        data_fetcher = self._install_frame(monkeypatch, frame)

        result = data_fetcher.get_financial_history("600000")

        assert result["as_of"] == "2026-03-31"
        assert [row["period"] for row in result["periods"]] == [
            "2026-03-31",
            "2025-12-31",
        ]

    def test_period_sources_fall_back_per_row(self, monkeypatch):
        frame = pd.DataFrame(
            {
                "报告期": ["2026-03-31", None],
                "报告日期": ["2026-03-30", "2025-12-31"],
                "净资产收益率": [9.0, 8.0],
            }
        )
        data_fetcher = self._install_frame(monkeypatch, frame)

        result = data_fetcher.get_financial_history("600000")

        assert [row["period"] for row in result["periods"]] == [
            "2026-03-31",
            "2025-12-31",
        ]

    def test_unparseable_period_is_not_used_as_as_of(self, monkeypatch):
        frame = pd.DataFrame({"报告期": ["not-a-date"], "净资产收益率": [8.0]})
        data_fetcher = self._install_frame(monkeypatch, frame)

        result = data_fetcher.get_financial_history("600000")

        assert result["as_of"] == ""
        assert result["periods"][0]["period"] == ""
