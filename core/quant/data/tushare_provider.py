"""Tushare Pro adapter implementing :class:`MarketDataProvider`.

The adapter is a pure translation layer: it never touches DuckDB, factors
or backtest logic. The Tushare SDK is imported lazily so tests and offline
environments only need an injected client.
"""

from __future__ import annotations

import math
import os
import random
import time
from collections.abc import Callable
from datetime import date, datetime
from typing import Any

import pandas as pd

from core.quant.errors import QuantError

_RETRYABLE_EXCEPTIONS = (TimeoutError, ConnectionError)

# Message fragments that mark transient server-side conditions (rate limits,
# throttling, gateway errors) which are safe to retry.
_RETRYABLE_MARKERS = (
    "每分钟",
    "访问频率",
    "过于频繁",
    "频次限制",
    "too many requests",
    "timeout",
    "timed out",
    "502",
    "503",
    "504",
)

# Message fragments that mark permanent failures: no amount of retrying
# changes the outcome, so the adapter fails fast with the endpoint name.
_FATAL_MARKERS = (
    "权限",
    "积分不足",
)

_MAX_ATTEMPTS = 5  # initial call plus at most 4 retries

_NAME_CHANGE_START_YEAR = 1998  # ST regime began; earlier names add nothing

_FIELDS_STOCK_BASIC = "ts_code,symbol,name,market,exchange,list_status,list_date,delist_date"
_FIELDS_TRADE_CAL = "exchange,cal_date,is_open,pretrade_date"
_FIELDS_NAMECHANGE = "ts_code,name,start_date,end_date,ann_date,change_reason"
_FIELDS_DIVIDEND = (
    "ts_code,end_date,ann_date,div_proc,stk_div,stk_bo_rate,stk_co_rate,"
    "cash_div,cash_div_tax,record_date,ex_date,pay_date,div_listdate,"
    "imp_ann_date,base_date,base_share"
)
_FIELDS_DAILY = "ts_code,trade_date,open,high,low,close,pre_close,change,pct_chg,vol,amount"
_FIELDS_ADJ_FACTOR = "ts_code,trade_date,adj_factor"
_FIELDS_DAILY_BASIC = (
    "ts_code,trade_date,close,turnover_rate,turnover_rate_f,volume_ratio,"
    "total_share,float_share,free_share,total_mv,circ_mv,limit_status"
)
_FIELDS_STK_LIMIT = "ts_code,trade_date,pre_close,up_limit,down_limit"
_FIELDS_SUSPEND = "ts_code,trade_date,suspend_timing,suspend_type"
_FIELDS_INDEX_DAILY = (
    "ts_code,trade_date,open,high,low,close,pre_close,change,pct_chg,vol,amount"
)
_FIELDS_DAILY_VALUATION = "ts_code,trade_date,pe_ttm,pb,ps_ttm,dv_ttm"
_FIELDS_MONEYFLOW = (
    "ts_code,trade_date,buy_sm_vol,buy_sm_amount,sell_sm_vol,sell_sm_amount,"
    "buy_md_vol,buy_md_amount,sell_md_vol,sell_md_amount,buy_lg_vol,"
    "buy_lg_amount,sell_lg_vol,sell_lg_amount,buy_elg_vol,buy_elg_amount,"
    "sell_elg_vol,sell_elg_amount,net_mf_vol,net_mf_amount"
)
_FIELDS_FINA_INDICATOR = (
    "ts_code,ann_date,end_date,update_flag,roe_yearly,q_roe,q_dt_roe,"
    "grossprofit_margin,q_gsprofit_margin,debt_to_assets,ocf_to_or,"
    "q_ocf_to_sales,q_sales_yoy,q_netprofit_yoy,dt_netprofit_yoy"
)
_FIELDS_FORECAST = (
    "ts_code,ann_date,end_date,type,p_change_min,p_change_max,"
    "net_profit_min,net_profit_max,last_parent_net,first_ann_date"
)
_FIELDS_INDEX_CLASSIFY = (
    "index_code,industry_name,level,industry_code,is_pub,parent_code,src"
)
_FIELDS_INDEX_MEMBER_ALL = (
    "l1_code,l1_name,l2_code,l2_name,l3_code,l3_name,"
    "ts_code,name,in_date,out_date,is_new"
)

_DATE_COLUMNS = (
    "trade_date",
    "cal_date",
    "pretrade_date",
    "start_date",
    "end_date",
    "ann_date",
    "list_date",
    "delist_date",
    "record_date",
    "ex_date",
    "pay_date",
    "div_listdate",
    "imp_ann_date",
    "base_date",
    "in_date",
    "out_date",
    "first_ann_date",
)


def _format_date(value: date) -> str:
    return value.strftime("%Y%m%d")


def _parse_date(value: Any) -> date | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = str(value).strip().replace("-", "")
    if not text or text.lower() in ("nan", "none", "nat"):
        return None
    return datetime.strptime(text, "%Y%m%d").date()


class TushareProvider:
    """Tushare Pro adapter with throttling and bounded retries.

    ``client`` and ``clock``/``sleep`` are injectable for offline tests. The
    token is resolved from the constructor argument or ``TUSHARE_TOKEN`` and
    must never leak into exception messages or logs.
    """

    def __init__(
        self,
        token: str | None = None,
        calls_per_minute: float = 180,
        client: Any | None = None,
        clock: Callable[[], float] | None = None,
        sleep: Callable[[float], None] | None = None,
    ) -> None:
        resolved = token or os.environ.get("TUSHARE_TOKEN") or None
        if not resolved:
            raise QuantError(
                "Tushare token missing: pass token or set TUSHARE_TOKEN"
            )
        self._token = resolved
        if calls_per_minute <= 0:
            raise QuantError("calls_per_minute must be positive")
        self._min_interval = 60.0 / calls_per_minute
        self._client = client
        self._clock = clock or time.monotonic
        self._sleep = sleep or time.sleep
        self._next_allowed: float | None = None
        self._rng = random.Random()

    @property
    def token(self) -> str:
        return self._token

    def _ensure_client(self) -> Any:
        if self._client is None:
            import tushare  # lazy: tests and offline runs never import it

            self._client = tushare.pro_api(self._token)
        return self._client

    def _throttle(self) -> None:
        now = self._clock()
        if self._next_allowed is not None and now < self._next_allowed:
            self._sleep(self._next_allowed - now)
        self._next_allowed = (
            max(now, self._next_allowed if self._next_allowed is not None else now)
            + self._min_interval
        )

    def _is_retryable(self, error: Exception) -> bool:
        if isinstance(error, _RETRYABLE_EXCEPTIONS):
            return True
        message = str(error)
        if any(marker in message for marker in _FATAL_MARKERS):
            return False
        return any(marker in message for marker in _RETRYABLE_MARKERS)

    def _redact(self, message: str) -> str:
        return message.replace(self._token, "***")

    def _call(self, api: str, **params: Any) -> pd.DataFrame:
        client = self._ensure_client()
        for attempt in range(_MAX_ATTEMPTS):
            self._throttle()
            try:
                frame = getattr(client, api)(**params)
            except Exception as error:
                last_attempt = attempt == _MAX_ATTEMPTS - 1
                if last_attempt or not self._is_retryable(error):
                    raise QuantError(
                        f"tushare {api} failed: {self._redact(str(error))}"
                    ) from error
                self._backoff(attempt)
                continue
            return self._normalize_dates(frame)
        raise QuantError(f"tushare {api} failed after {_MAX_ATTEMPTS} attempts")

    def _backoff(self, attempt: int) -> None:
        base = min(30.0, 0.5 * (2**attempt))
        if math.isfinite(base):
            self._sleep(base + self._rng.uniform(0.0, base * 0.25))

    def _normalize_dates(self, frame: pd.DataFrame) -> pd.DataFrame:
        if frame is None or frame.empty:
            return frame if frame is not None else pd.DataFrame()
        normalized = frame.copy()
        for column in _DATE_COLUMNS:
            if column in normalized.columns:
                normalized[column] = normalized[column].map(_parse_date)
        return normalized

    def stock_basic(self) -> pd.DataFrame:
        frames = []
        for status in ("L", "D", "P"):
            frame = self._call(
                "stock_basic", list_status=status, fields=_FIELDS_STOCK_BASIC
            )
            if frame is not None and not frame.empty:
                frames.append(frame)
        if not frames:
            return pd.DataFrame()
        return (
            pd.concat(frames, ignore_index=True)
            .drop_duplicates(subset=["ts_code"], keep="first")
            .reset_index(drop=True)
        )

    def trade_calendar(self, start: date, end: date) -> pd.DataFrame:
        """Calendar for both exchanges; SSE and SZSE trading days coincide.

        The design requires both exchange calendars in ``trade_calendar``;
        fetching them separately keeps the primary key meaningful.
        """
        frames = []
        for exchange in ("SSE", "SZSE"):
            frame = self._call(
                "trade_cal",
                exchange=exchange,
                start_date=_format_date(start),
                end_date=_format_date(end),
                fields=_FIELDS_TRADE_CAL,
            )
            if frame is not None and not frame.empty:
                frames.append(frame)
        if not frames:
            return pd.DataFrame()
        return pd.concat(frames, ignore_index=True)

    def name_changes(self) -> pd.DataFrame:
        """Full historical name changes, paged by start-year.

        The Tushare ``namechange`` endpoint caps a single call at 10000 rows;
        the full history exceeds that, so it is fetched one year at a time
        (roughly 400-500 records per year, starting from 1998 when the ST
        regime began).
        """
        frames = []
        current_year = datetime.now().year
        for year in range(_NAME_CHANGE_START_YEAR, current_year + 1):
            frame = self._call(
                "namechange",
                start_date=f"{year}0101",
                end_date=f"{year}1231",
                fields=_FIELDS_NAMECHANGE,
            )
            if frame is not None and not frame.empty:
                frames.append(frame)
        if not frames:
            return pd.DataFrame()
        return pd.concat(frames, ignore_index=True)

    def dividends(self, ts_code: str) -> pd.DataFrame:
        """Implemented cash/stock dividends for one security.

        Tushare returns multiple lifecycle rows for the same proposal. Only
        the final implemented row is usable for account simulation.
        """
        frame = self._call(
            "dividend", ts_code=ts_code, fields=_FIELDS_DIVIDEND
        )
        if frame is None or frame.empty:
            return pd.DataFrame()
        implemented = frame.loc[frame["div_proc"] == "实施"].copy()
        if implemented.empty:
            return implemented
        sort_columns = [
            column
            for column in ("imp_ann_date", "ann_date")
            if column in implemented.columns
        ]
        if sort_columns:
            implemented = implemented.sort_values(
                sort_columns, na_position="first"
            )
        return (
            implemented.drop_duplicates(
                subset=["ts_code", "record_date", "ex_date"], keep="last"
            )
            .reset_index(drop=True)
        )

    def daily(self, trade_date: date) -> pd.DataFrame:
        return self._call(
            "daily", trade_date=_format_date(trade_date), fields=_FIELDS_DAILY
        )

    def adj_factor(self, trade_date: date) -> pd.DataFrame:
        return self._call(
            "adj_factor", trade_date=_format_date(trade_date), fields=_FIELDS_ADJ_FACTOR
        )

    def daily_basic(self, trade_date: date) -> pd.DataFrame:
        return self._call(
            "daily_basic",
            trade_date=_format_date(trade_date),
            fields=_FIELDS_DAILY_BASIC,
        )

    def stock_limits(self, trade_date: date) -> pd.DataFrame:
        return self._call(
            "stk_limit", trade_date=_format_date(trade_date), fields=_FIELDS_STK_LIMIT
        )

    def suspensions(self, trade_date: date) -> pd.DataFrame:
        return self._call(
            "suspend_d", trade_date=_format_date(trade_date), fields=_FIELDS_SUSPEND
        )

    def index_daily(self, ts_code: str, start: date, end: date) -> pd.DataFrame:
        return self._call(
            "index_daily",
            ts_code=ts_code,
            start_date=_format_date(start),
            end_date=_format_date(end),
            fields=_FIELDS_INDEX_DAILY,
        )

    def daily_valuation(self, trade_date: date) -> pd.DataFrame:
        return self._call(
            "daily_basic",
            trade_date=_format_date(trade_date),
            fields=_FIELDS_DAILY_VALUATION,
        )

    def moneyflow(self, trade_date: date) -> pd.DataFrame:
        return self._call(
            "moneyflow",
            trade_date=_format_date(trade_date),
            fields=_FIELDS_MONEYFLOW,
        )

    def financial_indicators(
        self, ts_code: str, start: date, end: date
    ) -> pd.DataFrame:
        """Fetch a stock's indicators in bounded report-period chunks.

        ``fina_indicator`` is capped at 100 rows and commonly returns both
        update flags for one filing. Six-year chunks normally contain 48
        quarterly flag rows, leaving ample room for corrections below the cap.
        For an identical announcement/report pair the original row (flag 0)
        is retained to avoid silently importing later restatements into the
        historical point-in-time record.
        """
        if start > end:
            raise QuantError("financial indicator start must not exceed end")
        frames: list[pd.DataFrame] = []
        chunk_start = start
        while chunk_start <= end:
            chunk_end = min(
                end,
                date(chunk_start.year + 5, 12, 31),
            )
            frame = self._call(
                "fina_indicator",
                ts_code=ts_code,
                start_date=_format_date(chunk_start),
                end_date=_format_date(chunk_end),
                fields=_FIELDS_FINA_INDICATOR,
            )
            if frame is not None and not frame.empty:
                frames.append(frame)
            chunk_start = date(chunk_end.year + 1, 1, 1)
        if not frames:
            return pd.DataFrame(columns=_FIELDS_FINA_INDICATOR.split(","))
        combined = pd.concat(frames, ignore_index=True)
        combined["_original"] = combined["update_flag"].astype(str).eq("0")
        combined = combined.sort_values(
            ["ts_code", "ann_date", "end_date", "_original"],
            ascending=[True, True, True, False],
            kind="mergesort",
        )
        return (
            combined.drop_duplicates(
                subset=["ts_code", "ann_date", "end_date"], keep="first"
            )
            .drop(columns="_original")
            .reset_index(drop=True)
        )

    def forecasts(
        self, ts_code: str, start: date, end: date
    ) -> pd.DataFrame:
        frame = self._call(
            "forecast",
            ts_code=ts_code,
            start_date=_format_date(start),
            end_date=_format_date(end),
            fields=_FIELDS_FORECAST,
        )
        columns = _FIELDS_FORECAST.replace("type", "forecast_type").split(",")
        if frame is None or frame.empty:
            return pd.DataFrame(columns=columns)
        normalized = frame.rename(columns={"type": "forecast_type"}).copy()
        return (
            normalized.drop_duplicates(
                subset=["ts_code", "ann_date", "end_date", "forecast_type"],
                keep="last",
            )
            .reindex(columns=columns)
            .reset_index(drop=True)
        )

    def industry_classify(self, src: str = "SW2021") -> pd.DataFrame:
        frame = self._call(
            "index_classify", src=src, fields=_FIELDS_INDEX_CLASSIFY
        )
        if frame is None or frame.empty:
            return pd.DataFrame()
        normalized = frame.copy()
        normalized["src"] = src
        return normalized

    def industry_members(
        self, index_code: str, level: str = "L1", is_new: str = "Y"
    ) -> pd.DataFrame:
        normalized_level = str(level).upper()
        if normalized_level not in {"L1", "L2", "L3"}:
            raise QuantError(
                f"unknown industry level {level!r}: expected L1, L2 or L3"
            )
        normalized_is_new = str(is_new).upper()
        code_column = f"{normalized_level.lower()}_code"
        frame = self._call(
            "index_member_all",
            **{
                code_column: index_code,
                "is_new": normalized_is_new,
                "fields": _FIELDS_INDEX_MEMBER_ALL,
            },
        )
        columns = ["index_code", "ts_code", "in_date", "out_date", "is_new"]
        if frame is None or frame.empty:
            return pd.DataFrame(columns=columns)
        normalized = frame.rename(columns={code_column: "index_code"}).copy()
        normalized["index_code"] = normalized["index_code"].fillna(index_code)
        return normalized.reindex(columns=columns)
