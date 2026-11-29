from __future__ import annotations

from datetime import date

import pandas as pd
import pytest

from core.quant.data.provider import MarketDataProvider
from core.quant.data.tushare_provider import TushareProvider
from core.quant.errors import QuantError


class FakeTushareClient:
    """Records API calls and returns configured frames or raises configured errors."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, object]]] = []
        self._frames: dict[str, list[pd.DataFrame]] = {}
        self._errors: dict[str, list[Exception]] = {}

    def configure_frames(self, api: str, *frames: pd.DataFrame) -> None:
        self._frames[api] = list(frames)

    def configure_errors(self, api: str, *errors: Exception) -> None:
        self._errors[api] = list(errors)

    def call_count(self, api: str) -> int:
        return sum(1 for name, _ in self.calls if name == api)

    def __getattr__(self, api: str) -> object:
        if api.startswith("_"):
            raise AttributeError(api)

        def _call(**kwargs: object) -> pd.DataFrame:
            self.calls.append((api, dict(kwargs)))
            errors = self._errors.get(api)
            if errors:
                raise errors.pop(0)
            frames = self._frames.get(api)
            if frames:
                return frames.pop(0).copy()
            return pd.DataFrame()

        return _call


def make_provider(
    client: FakeTushareClient,
    token: str = "TEST-TOKEN-123",
    calls_per_minute: float = 10_000_000,
    clock=None,
    sleep=None,
) -> TushareProvider:
    return TushareProvider(
        token=token,
        calls_per_minute=calls_per_minute,
        client=client,
        clock=clock,
        sleep=sleep if sleep is not None else lambda _seconds: None,
    )


def test_protocol_exists() -> None:
    assert callable(MarketDataProvider.stock_basic)
    for method_name in (
        "trade_calendar",
        "name_changes",
        "dividends",
        "daily",
        "adj_factor",
        "daily_basic",
        "moneyflow",
        "stock_limits",
        "suspensions",
        "index_daily",
        "industry_classify",
        "industry_members",
    ):
        assert callable(getattr(MarketDataProvider, method_name))


def test_missing_token_raises_quant_error(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("TUSHARE_TOKEN", raising=False)
    with pytest.raises(QuantError, match="(?i)token"):
        TushareProvider(token=None)
    with pytest.raises(QuantError, match="(?i)token"):
        TushareProvider(token="")


def test_token_falls_back_to_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TUSHARE_TOKEN", "ENV-TOKEN-456")
    provider = TushareProvider(token=None)
    assert provider.token == "ENV-TOKEN-456"


def test_each_method_calls_expected_endpoint_and_params() -> None:
    client = FakeTushareClient()
    provider = make_provider(client)

    provider.stock_basic()
    provider.trade_calendar(date(2026, 1, 5), date(2026, 1, 16))
    provider.name_changes()
    provider.daily(date(2026, 1, 6))
    provider.adj_factor(date(2026, 1, 6))
    provider.daily_basic(date(2026, 1, 6))
    provider.daily_valuation(date(2026, 1, 6))
    provider.moneyflow(date(2026, 1, 6))
    provider.financial_indicators(
        "600000.SH", date(2016, 1, 1), date(2026, 8, 27)
    )
    provider.forecasts("600000.SH", date(2016, 1, 1), date(2026, 8, 27))
    provider.stock_limits(date(2026, 1, 6))
    provider.suspensions(date(2026, 1, 6))
    provider.index_daily("000300.SH", date(2026, 1, 5), date(2026, 1, 16))
    provider.industry_classify()
    provider.industry_members("801010.SI")

    calls = dict(client.calls)

    stock_basic_calls = [
        kwargs for name, kwargs in client.calls if name == "stock_basic"
    ]
    assert {kwargs["list_status"] for kwargs in stock_basic_calls} == {
        "L",
        "D",
        "P",
    }
    assert all("ts_code" in kwargs["fields"] for kwargs in stock_basic_calls)
    assert all("market" in kwargs["fields"] for kwargs in stock_basic_calls)

    trade_cal_calls = [kwargs for name, kwargs in client.calls if name == "trade_cal"]
    assert sorted(kwargs["exchange"] for kwargs in trade_cal_calls) == ["SSE", "SZSE"]
    for kwargs in trade_cal_calls:
        assert kwargs["start_date"] == "20260105"
        assert kwargs["end_date"] == "20260116"
        assert "exchange" in kwargs["fields"]
        assert "cal_date" in kwargs["fields"]
        assert "pretrade_date" in kwargs["fields"]

    assert "ts_code" in calls["namechange"]["fields"]
    assert "start_date" in calls["namechange"]["fields"]
    assert "change_reason" in calls["namechange"]["fields"]

    assert calls["daily"]["trade_date"] == "20260106"
    assert "vol" in calls["daily"]["fields"]
    assert "amount" in calls["daily"]["fields"]

    assert calls["adj_factor"]["trade_date"] == "20260106"
    assert "adj_factor" in calls["adj_factor"]["fields"]

    daily_basic_calls = [kwargs for name, kwargs in client.calls if name == "daily_basic"]
    assert daily_basic_calls[0]["trade_date"] == "20260106"
    assert "volume_ratio" in daily_basic_calls[0]["fields"]
    assert "limit_status" in daily_basic_calls[0]["fields"]
    assert daily_basic_calls[1]["trade_date"] == "20260106"
    assert "pe_ttm" in daily_basic_calls[1]["fields"]
    assert "dv_ttm" in daily_basic_calls[1]["fields"]

    assert calls["moneyflow"]["trade_date"] == "20260106"
    assert "buy_elg_amount" in calls["moneyflow"]["fields"]
    assert "sell_sm_amount" in calls["moneyflow"]["fields"]

    fina_calls = [kwargs for name, kwargs in client.calls if name == "fina_indicator"]
    assert len(fina_calls) == 2
    assert fina_calls[0]["ts_code"] == "600000.SH"
    assert fina_calls[0]["start_date"] == "20160101"
    assert fina_calls[-1]["end_date"] == "20260827"
    assert "roe_yearly" in fina_calls[0]["fields"]
    assert "q_netprofit_yoy" in fina_calls[0]["fields"]

    forecast_call = calls["forecast"]
    assert forecast_call["ts_code"] == "600000.SH"
    assert forecast_call["start_date"] == "20160101"
    assert forecast_call["end_date"] == "20260827"
    assert "p_change_min" in forecast_call["fields"]
    assert "first_ann_date" in forecast_call["fields"]

    assert calls["stk_limit"]["trade_date"] == "20260106"
    assert "up_limit" in calls["stk_limit"]["fields"]
    assert "down_limit" in calls["stk_limit"]["fields"]

    assert calls["suspend_d"]["trade_date"] == "20260106"
    assert "suspend_type" in calls["suspend_d"]["fields"]

    assert calls["index_daily"]["ts_code"] == "000300.SH"
    assert calls["index_daily"]["start_date"] == "20260105"
    assert calls["index_daily"]["end_date"] == "20260116"
    assert calls["index_classify"]["src"] == "SW2021"
    assert calls["index_member_all"]["l1_code"] == "801010.SI"


def test_financial_indicators_prefer_original_row_for_same_announcement() -> None:
    client = FakeTushareClient()
    client.configure_frames(
        "fina_indicator",
        pd.DataFrame(
            [
                {
                    "ts_code": "600000.SH",
                    "ann_date": "20240430",
                    "end_date": "20240331",
                    "update_flag": "1",
                    "roe_yearly": 9.9,
                },
                {
                    "ts_code": "600000.SH",
                    "ann_date": "20240430",
                    "end_date": "20240331",
                    "update_flag": "0",
                    "roe_yearly": 8.8,
                },
            ]
        ),
    )
    provider = make_provider(client)

    frame = provider.financial_indicators(
        "600000.SH", date(2024, 1, 1), date(2024, 12, 31)
    )

    assert len(frame) == 1
    assert frame.loc[0, "update_flag"] == "0"
    assert frame.loc[0, "roe_yearly"] == 8.8


def test_industry_members_normalize_l1_payload() -> None:
    client = FakeTushareClient()
    client.configure_frames(
        "index_member_all",
        pd.DataFrame(
            [
                {
                    "l1_code": "801010.SI",
                    "l1_name": "农林牧渔",
                    "ts_code": "600000.SH",
                    "in_date": "20200102",
                    "out_date": "",
                    "is_new": "Y",
                }
            ]
        ),
    )
    provider = make_provider(client)

    frame = provider.industry_members("801010.SI", level="L1", is_new="N")

    assert frame.loc[0, "index_code"] == "801010.SI"
    assert frame.loc[0, "in_date"] == date(2020, 1, 2)
    assert frame.loc[0, "out_date"] is None
    assert client.calls[-1][1]["is_new"] == "N"
    assert list(frame.columns) == [
        "index_code",
        "ts_code",
        "in_date",
        "out_date",
        "is_new",
    ]


def test_industry_members_rejects_unknown_level() -> None:
    provider = make_provider(FakeTushareClient())

    with pytest.raises(QuantError, match="industry level"):
        provider.industry_members("801010.SI", level="L4")


def test_date_columns_are_converted_to_date_type() -> None:
    client = FakeTushareClient()
    client.configure_frames(
        "daily",
        pd.DataFrame(
            {
                "ts_code": ["600000.SH"],
                "trade_date": ["20260106"],
                "open": [10.0],
                "high": [10.5],
                "low": [9.8],
                "close": [10.2],
                "pre_close": [10.0],
                "vol": [1000.0],
                "amount": [10200.0],
            }
        ),
    )
    client.configure_frames(
        "stock_basic",
        pd.DataFrame(
            {
                "ts_code": ["600000.SH"],
                "list_date": ["19991110"],
                "list_status": ["L"],
            }
        ),
    )
    provider = make_provider(client)

    daily = provider.daily(date(2026, 1, 6))
    assert isinstance(daily["trade_date"].iloc[0], date)
    assert daily["trade_date"].iloc[0] == date(2026, 1, 6)

    basic = provider.stock_basic()
    assert isinstance(basic["list_date"].iloc[0], date)
    assert basic["list_date"].iloc[0] == date(1999, 11, 10)


def test_stock_basic_combines_all_historical_statuses_without_duplicates() -> None:
    client = FakeTushareClient()
    client.configure_frames(
        "stock_basic",
        pd.DataFrame(
            [{"ts_code": "600000.SH", "list_status": "L"}]
        ),
        pd.DataFrame(
            [{"ts_code": "600001.SH", "list_status": "D"}]
        ),
        pd.DataFrame(
            [
                {"ts_code": "600002.SH", "list_status": "P"},
                {"ts_code": "600000.SH", "list_status": "P"},
            ]
        ),
    )
    provider = make_provider(client)

    frame = provider.stock_basic()

    assert set(frame["ts_code"]) == {
        "600000.SH",
        "600001.SH",
        "600002.SH",
    }
    assert frame["ts_code"].is_unique


def test_dividends_keeps_implemented_actions_and_latest_duplicate() -> None:
    client = FakeTushareClient()
    client.configure_frames(
        "dividend",
        pd.DataFrame(
            [
                {
                    "ts_code": "600000.SH",
                    "end_date": "20231231",
                    "ann_date": "20240301",
                    "div_proc": "预案",
                    "cash_div": 0.1,
                    "record_date": "20240607",
                    "ex_date": "20240610",
                    "pay_date": "20240610",
                },
                {
                    "ts_code": "600000.SH",
                    "end_date": "20231231",
                    "ann_date": "20240605",
                    "div_proc": "实施",
                    "cash_div": 0.2,
                    "record_date": "20240607",
                    "ex_date": "20240610",
                    "pay_date": "20240610",
                },
                {
                    "ts_code": "600000.SH",
                    "end_date": "20231231",
                    "ann_date": "20240606",
                    "div_proc": "实施",
                    "cash_div": 0.25,
                    "record_date": "20240607",
                    "ex_date": "20240610",
                    "pay_date": "20240610",
                },
            ]
        ),
    )
    provider = make_provider(client)

    frame = provider.dividends("600000.SH")

    assert len(frame) == 1
    assert frame.iloc[0]["cash_div"] == pytest.approx(0.25)
    assert frame.iloc[0]["record_date"] == date(2024, 6, 7)
    call = next(kwargs for name, kwargs in client.calls if name == "dividend")
    assert call["ts_code"] == "600000.SH"
    assert "div_listdate" in call["fields"]


def test_retries_transient_errors_then_succeeds() -> None:
    client = FakeTushareClient()
    client.configure_errors(
        "daily", TimeoutError("read timed out"), Exception("抱歉，您每分钟最多访问该接口5次")
    )
    client.configure_frames("daily", pd.DataFrame({"ts_code": ["600000.SH"]}))
    provider = make_provider(client)

    frame = provider.daily(date(2026, 1, 6))

    assert not frame.empty
    assert client.call_count("daily") == 3


def test_transient_errors_exhaust_retries() -> None:
    client = FakeTushareClient()
    client.configure_errors(
        "daily",
        TimeoutError("read timed out"),
        TimeoutError("read timed out"),
        TimeoutError("read timed out"),
        TimeoutError("read timed out"),
        TimeoutError("read timed out"),
    )
    provider = make_provider(client)

    with pytest.raises(QuantError):
        provider.daily(date(2026, 1, 6))

    assert client.call_count("daily") == 5


def test_permission_error_fails_without_retry() -> None:
    client = FakeTushareClient()
    client.configure_errors("daily", Exception("抱歉，您没有访问该接口的权限"))
    provider = make_provider(client)

    with pytest.raises(QuantError) as exc_info:
        provider.daily(date(2026, 1, 6))

    assert client.call_count("daily") == 1
    assert "daily" in str(exc_info.value)


def test_param_error_fails_without_retry() -> None:
    client = FakeTushareClient()
    client.configure_errors("daily", Exception("日期参数不能为空"))
    provider = make_provider(client)

    with pytest.raises(QuantError):
        provider.daily(date(2026, 1, 6))

    assert client.call_count("daily") == 1


def test_error_message_never_contains_token() -> None:
    client = FakeTushareClient()
    client.configure_errors("daily", Exception("auth failed for TEST-TOKEN-123"))
    provider = make_provider(client, token="TEST-TOKEN-123")

    with pytest.raises(QuantError) as exc_info:
        provider.daily(date(2026, 1, 6))

    assert "TEST-TOKEN-123" not in str(exc_info.value)


def test_throttle_sleeps_between_calls() -> None:
    client = FakeTushareClient()
    sleep_durations: list[float] = []
    provider = make_provider(
        client,
        calls_per_minute=60,
        clock=lambda: 1000.0,
        sleep=sleep_durations.append,
    )

    provider.stock_basic()
    provider.stock_basic()

    # 每次公开调用包含 L/D/P 三次受限请求；六次请求之间共节流五次。
    assert len(sleep_durations) == 5
    assert sleep_durations == pytest.approx([1.0, 2.0, 3.0, 4.0, 5.0])


class SegmentedNamechangeClient:
    """Serves namechange rows per start-year segment, like the real API."""

    def __init__(self, year_rows: dict[int, pd.DataFrame]) -> None:
        self.year_rows = year_rows
        self.calls: list[dict[str, object]] = []

    def namechange(self, **kwargs: object) -> pd.DataFrame:
        self.calls.append(dict(kwargs))
        start_year = int(str(kwargs["start_date"])[:4])
        return self.year_rows.get(start_year, pd.DataFrame())


def _namechange_row(ts_code: str, name: str, start_date: str) -> pd.DataFrame:
    return pd.DataFrame(
        [
            {
                "ts_code": ts_code,
                "name": name,
                "start_date": start_date,
                "end_date": None,
                "ann_date": start_date,
                "change_reason": "测试",
            }
        ]
    )


def test_name_changes_paginates_by_year() -> None:
    client = SegmentedNamechangeClient(
        {
            2020: _namechange_row("600000.SH", "ST浦发", "20200101"),
            2021: _namechange_row("000001.SZ", "平安银行", "20210301"),
        }
    )
    provider = make_provider(client)

    frame = provider.name_changes()

    assert len(frame) == 2
    assert set(frame["ts_code"]) == {"600000.SH", "000001.SZ"}
    requested_years = {int(str(call["start_date"])[:4]) for call in client.calls}
    assert {2020, 2021} <= requested_years
    assert len(client.calls) >= 28  # covers 1998 through the current year
