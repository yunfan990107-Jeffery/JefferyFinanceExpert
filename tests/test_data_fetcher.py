"""data_fetcher 单元测试 —— 以 mock 为主（网络不可靠环境）。

测试缓存读写、接口契约、降级逻辑。
"""
from __future__ import annotations
import inspect
import sqlite3
from datetime import date, timedelta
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
    @staticmethod
    def _create_kline_database(database):
        connection = sqlite3.connect(database)
        connection.execute(
            "CREATE TABLE daily_k (code TEXT, date TEXT, open REAL, high REAL, "
            "low REAL, close REAL, volume REAL)"
        )
        connection.execute(
            "CREATE TABLE kline_cache (code TEXT, date TEXT, open REAL, high REAL, "
            "low REAL, close REAL, volume REAL, PRIMARY KEY (code, date))"
        )
        return connection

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

    def test_metadata_identifies_daily_k_source(self, tmp_path, monkeypatch):
        from core import data_fetcher

        database = tmp_path / "market.sqlite"
        connection = self._create_kline_database(database)
        recent_dates = [date.today() - timedelta(days=offset) for offset in range(4, -1, -1)]
        for trading_day in recent_dates:
            connection.execute(
                "INSERT INTO daily_k VALUES (?, ?, ?, ?, ?, ?, ?)",
                ("600000", trading_day.isoformat(), 9, 11, 8, 10, 100),
            )
        connection.commit()
        connection.close()
        monkeypatch.setattr(data_fetcher, "CACHE_DB", database)

        result = data_fetcher.get_kline_with_source("600000", days=5)

        assert result["source_id"] == "daily_k"
        assert result["source_category"] == "structured_market_data"
        assert result["data"] == data_fetcher.get_kline("600000", days=5)
        assert result["fetched_at"].utcoffset() is not None

    def test_metadata_identifies_kline_cache_source(self, tmp_path, monkeypatch):
        from core import data_fetcher

        database = tmp_path / "market.sqlite"
        connection = self._create_kline_database(database)
        for offset in range(5):
            connection.execute(
                "INSERT INTO kline_cache VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    "600000",
                    (date.today() - timedelta(days=4 - offset)).isoformat(),
                    9,
                    11,
                    8,
                    10,
                    100,
                ),
            )
        connection.commit()
        connection.close()
        monkeypatch.setattr(data_fetcher, "CACHE_DB", database)
        monkeypatch.setattr(data_fetcher, "_get_ak", lambda: pytest.fail("unexpected fetch"))

        result = data_fetcher.get_kline_with_source("600000", days=5)

        assert result["source_id"] == "kline_cache"
        assert len(result["data"]) == 5

    def test_metadata_identifies_akshare_source(self, tmp_path, monkeypatch):
        from core import data_fetcher

        database = tmp_path / "market.sqlite"
        self._create_kline_database(database).close()
        monkeypatch.setattr(data_fetcher, "CACHE_DB", database)

        class FakeAk:
            @staticmethod
            def stock_zh_a_hist(**kwargs):
                return pd.DataFrame(
                    [
                        {
                            "日期": (date.today() - timedelta(days=4 - offset)).isoformat(),
                            "开盘": 9,
                            "最高": 11,
                            "最低": 8,
                            "收盘": 10,
                            "成交量": 100,
                        }
                        for offset in range(5)
                    ]
                )

        monkeypatch.setattr(data_fetcher, "_get_ak", lambda: FakeAk())

        result = data_fetcher.get_kline_with_source("600000", days=5)

        assert result["source_id"] == "akshare_stock_zh_a_hist"
        assert len(result["data"]) == 5

    def test_failed_akshare_fetch_reports_cached_source(
        self, tmp_path, monkeypatch, caplog
    ):
        from core import data_fetcher

        database = tmp_path / "market.sqlite"
        connection = self._create_kline_database(database)
        connection.execute(
            "INSERT INTO kline_cache VALUES (?, ?, ?, ?, ?, ?, ?)",
            ("600000", date.today().isoformat(), 9, 11, 8, 10, 100),
        )
        connection.commit()
        connection.close()
        monkeypatch.setattr(data_fetcher, "CACHE_DB", database)

        class FakeAk:
            @staticmethod
            def stock_zh_a_hist(**kwargs):
                raise RuntimeError("upstream detail")

        monkeypatch.setattr(data_fetcher, "_get_ak", lambda: FakeAk())

        with caplog.at_level("WARNING", logger=data_fetcher.__name__):
            result = data_fetcher.get_kline_with_source("600000", days=5)

        assert result["source_id"] == "kline_cache"
        assert len(result["data"]) == 1
        assert "kline fetch failed for 600000: RuntimeError" in caplog.text

    def test_installed_akshare_supports_financial_analysis_interface(self):
        from core import data_fetcher

        ak = data_fetcher._get_ak()
        if ak is None:
            pytest.skip("AkShare is not installed")
        analysis = getattr(ak, "stock_financial_analysis_indicator_em", None)
        balance = getattr(ak, "stock_balance_sheet_by_report_em", None)
        assert callable(analysis)
        assert list(inspect.signature(analysis).parameters)[:2] == ["symbol", "indicator"]
        assert callable(balance)
        assert list(inspect.signature(balance).parameters) == ["symbol"]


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
    def _install_frame(monkeypatch, frame, balance_frame=None):
        from core import data_fetcher

        balance_frame = pd.DataFrame() if balance_frame is None else balance_frame

        class FakeAk:
            @staticmethod
            def stock_financial_analysis_indicator_em(*, symbol, indicator):
                assert symbol == "600000.SH"
                assert indicator == "按报告期"
                return frame

            @staticmethod
            def stock_balance_sheet_by_report_em(*, symbol):
                assert symbol == "SH600000"
                return balance_frame

        monkeypatch.setattr(data_fetcher, "_get_ak", lambda: FakeAk())
        return data_fetcher

    @pytest.mark.parametrize(
        ("code", "expected_symbol"),
        [
            ("600000", "600000.SH"),
            ("000001", "000001.SZ"),
            ("430047", "430047.BJ"),
            ("920118", "920118.BJ"),
        ],
    )
    def test_uses_real_em_interface_and_market_symbol(self, monkeypatch, code, expected_symbol):
        from core import data_fetcher

        calls = []

        class FakeAk:
            @staticmethod
            def stock_financial_analysis_indicator_em(*, symbol, indicator):
                calls.append((symbol, indicator))
                return pd.DataFrame(
                    [{"REPORT_DATE": "2026-06-30", "ROEJQ": 1, "XSJLL": 2,
                      "ZCFZL": 3, "TOTALOPERATEREVE": 4, "PARENTNETPROFIT": 5}]
                )

            @staticmethod
            def stock_balance_sheet_by_report_em(*, symbol):
                pytest.fail("balance sheet must not be fetched when ZCFZL is present")

        monkeypatch.setattr(data_fetcher, "_get_ak", lambda: FakeAk())

        result = data_fetcher.get_financial_history(code)

        assert calls == [(expected_symbol, "按报告期")]
        assert result["periods"][0]["roe"] == 1

    def test_compact_columns_fall_back_and_balance_rows_align_by_report_date(
        self, monkeypatch
    ):
        analysis = pd.DataFrame(
            [
                {
                    "REPORT_DATE": "2025-12-31 00:00:00",
                    "ROE_DILUTED": 8.0,
                    "NET_PROFIT_RATIO": 18.0,
                    "TOTALOPERATEREVE": 80.0,
                    "PARENTNETPROFIT": 8.0,
                },
                {
                    "REPORT_DATE": "2026-03-31 00:00:00",
                    "ROE_DILUTED": 9.0,
                    "NET_PROFIT_RATIO": 19.0,
                    "TOTALOPERATEREVE": 90.0,
                    "PARENTNETPROFIT": 9.0,
                },
                {
                    "REPORT_DATE": "2025-09-30 00:00:00",
                    "ROE_DILUTED": 7.0,
                    "NET_PROFIT_RATIO": 17.0,
                    "TOTALOPERATEREVE": 70.0,
                    "PARENTNETPROFIT": 7.0,
                },
            ]
        )
        balance = pd.DataFrame(
            [
                {
                    "REPORT_DATE": "2025-12-31",
                    "TOTAL_LIABILITIES": 40.0,
                    "TOTAL_ASSETS": 100.0,
                },
                {
                    "REPORT_DATE": "2026-03-31",
                    "TOTAL_LIABILITIES": 55.0,
                    "TOTAL_ASSETS": 100.0,
                },
            ]
        ).sample(frac=1, random_state=3)
        data_fetcher = self._install_frame(monkeypatch, analysis, balance)

        result = data_fetcher.get_financial_history("600000")

        assert result["periods"] == [
            {
                "period": "2026-03-31",
                "roe": 9.0,
                "net_margin": 19.0,
                "debt_ratio": 55.0,
                "revenue": 90.0,
                "net_profit": 9.0,
            },
            {
                "period": "2025-12-31",
                "roe": 8.0,
                "net_margin": 18.0,
                "debt_ratio": 40.0,
                "revenue": 80.0,
                "net_profit": 8.0,
            },
            {
                "period": "2025-09-30",
                "roe": 7.0,
                "net_margin": 17.0,
                "debt_ratio": None,
                "revenue": 70.0,
                "net_profit": 7.0,
            },
        ]

    def test_preferred_analysis_columns_win_without_balance_fetch(self, monkeypatch):
        from core import data_fetcher

        class FakeAk:
            @staticmethod
            def stock_financial_analysis_indicator_em(*, symbol, indicator):
                return pd.DataFrame(
                    [
                        {
                            "REPORT_DATE": "2026-03-31",
                            "ROEJQ": 9.0,
                            "ROE_DILUTED": 1.0,
                            "XSJLL": 19.0,
                            "NET_PROFIT_RATIO": 2.0,
                            "ZCFZL": 55.0,
                            "TOTALOPERATEREVE": 90.0,
                            "PARENTNETPROFIT": 9.0,
                        }
                    ]
                )

            @staticmethod
            def stock_balance_sheet_by_report_em(*, symbol):
                pytest.fail("balance sheet must not be fetched when ZCFZL is present")

        monkeypatch.setattr(data_fetcher, "_get_ak", lambda: FakeAk())

        row = data_fetcher.get_financial_history("600000")["periods"][0]

        assert row["roe"] == 9.0
        assert row["net_margin"] == 19.0
        assert row["debt_ratio"] == 55.0

    @pytest.mark.parametrize(
        ("code", "analysis_symbol", "balance_symbol"),
        [
            ("600000", "600000.SH", "SH600000"),
            ("000001", "000001.SZ", "SZ000001"),
            ("920118", "920118.BJ", "BJ920118"),
        ],
    )
    def test_balance_sheet_uses_official_prefixed_symbol(
        self, monkeypatch, code, analysis_symbol, balance_symbol
    ):
        from core import data_fetcher

        calls = []

        class FakeAk:
            @staticmethod
            def stock_financial_analysis_indicator_em(*, symbol, indicator):
                calls.append(("analysis", symbol, indicator))
                return pd.DataFrame(
                    [
                        {
                            "REPORT_DATE": "2026-03-31",
                            "ROE_DILUTED": 9.0,
                            "NET_PROFIT_RATIO": 19.0,
                            "TOTALOPERATEREVE": 90.0,
                            "PARENTNETPROFIT": 9.0,
                        }
                    ]
                )

            @staticmethod
            def stock_balance_sheet_by_report_em(*, symbol):
                calls.append(("balance", symbol))
                return pd.DataFrame(
                    [
                        {
                            "REPORT_DATE": "2026-03-31",
                            "TOTAL_LIABILITIES": 55.0,
                            "TOTAL_ASSETS": 100.0,
                        }
                    ]
                )

        monkeypatch.setattr(data_fetcher, "_get_ak", lambda: FakeAk())

        result = data_fetcher.get_financial_history(code)

        assert calls == [
            ("analysis", analysis_symbol, "按报告期"),
            ("balance", balance_symbol),
        ]
        assert result["periods"][0]["debt_ratio"] == 55.0

    @pytest.mark.parametrize("total_assets", [None, 0.0, float("nan"), float("inf")])
    def test_invalid_balance_denominator_yields_missing_debt_ratio(
        self, monkeypatch, total_assets
    ):
        analysis = pd.DataFrame(
            [
                {
                    "REPORT_DATE": "2026-03-31",
                    "ROE_DILUTED": 9.0,
                    "NET_PROFIT_RATIO": 19.0,
                    "TOTALOPERATEREVE": 90.0,
                    "PARENTNETPROFIT": 9.0,
                }
            ]
        )
        balance = pd.DataFrame(
            [
                {
                    "REPORT_DATE": "2026-03-31",
                    "TOTAL_LIABILITIES": 55.0,
                    "TOTAL_ASSETS": total_assets,
                }
            ]
        )
        data_fetcher = self._install_frame(monkeypatch, analysis, balance)

        result = data_fetcher.get_financial_history("600000")

        assert result["periods"][0]["debt_ratio"] is None

    def test_balance_failure_warns_and_preserves_compact_analysis_fields(
        self, monkeypatch, caplog
    ):
        from core import data_fetcher

        class FakeAk:
            @staticmethod
            def stock_financial_analysis_indicator_em(*, symbol, indicator):
                return pd.DataFrame(
                    [
                        {
                            "REPORT_DATE": "2026-03-31",
                            "ROE_DILUTED": 9.0,
                            "NET_PROFIT_RATIO": 19.0,
                            "TOTALOPERATEREVE": 90.0,
                            "PARENTNETPROFIT": 9.0,
                        }
                    ]
                )

            @staticmethod
            def stock_balance_sheet_by_report_em(*, symbol):
                raise RuntimeError("sensitive-balance-detail")

        monkeypatch.setattr(data_fetcher, "_get_ak", lambda: FakeAk())

        with caplog.at_level("WARNING", logger=data_fetcher.__name__):
            result = data_fetcher.get_financial_history("600000")

        assert result["periods"][0] == {
            "period": "2026-03-31",
            "roe": 9.0,
            "net_margin": 19.0,
            "debt_ratio": None,
            "revenue": 90.0,
            "net_profit": 9.0,
        }
        assert "balance sheet fetch failed for SH600000: RuntimeError" in caplog.text
        assert "sensitive-balance-detail" not in caplog.text

    @pytest.mark.parametrize("code", ["100001", "900001"])
    def test_unknown_market_code_returns_empty(self, monkeypatch, code):
        from core import data_fetcher
        monkeypatch.setattr(data_fetcher, "_get_ak", lambda: object())

        assert data_fetcher.get_financial_history(code) == {"as_of": "", "periods": []}

    def test_fetch_failure_logs_warning_without_exception_details(
        self, monkeypatch, caplog
    ):
        from core import data_fetcher

        class FakeAk:
            @staticmethod
            def stock_financial_analysis_indicator_em(*, symbol, indicator):
                raise RuntimeError("sensitive-upstream-detail")

        monkeypatch.setattr(data_fetcher, "_get_ak", lambda: FakeAk())

        with caplog.at_level("WARNING", logger=data_fetcher.__name__):
            result = data_fetcher.get_financial_history("600000")

        assert result == {"as_of": "", "periods": []}
        assert "financial history fetch failed for 600000.SH: RuntimeError" in caplog.text
        assert "sensitive-upstream-detail" not in caplog.text

    def test_returns_most_recent_periods_first_and_truncates(self, monkeypatch):
        dates = pd.date_range("2023-03-31", periods=14, freq="QE")
        frame = pd.DataFrame(
            {
                "REPORT_DATE": dates.astype(str),
                "ROEJQ": list(range(14)),
                "XSJLL": [20.0] * 14,
                "ZCFZL": [40.0] * 14,
                "TOTALOPERATEREVE": [100.0] * 14,
                "PARENTNETPROFIT": [10.0] * 14,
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
