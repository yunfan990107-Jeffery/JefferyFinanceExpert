"""Full and incremental Tushare synchronization with idempotent partitions."""

from __future__ import annotations

import datetime as dt
from collections.abc import Callable
from datetime import date, timedelta

import pandas as pd

from core.quant.data.provider import MarketDataProvider
from core.quant.data.repository import QuantRepository
from core.quant.errors import QuantError

DEFAULT_SYNC_START = date(2010, 1, 1)
DEFAULT_INDEX_CODES = ("000300.SH",)

_PARTITION_ENDPOINT = "daily_partition"
_MONEYFLOW_ENDPOINT = "moneyflow_partition"
_FINA_INDICATOR_ENDPOINT = "fina_indicator"
_FINA_ANNOUNCEMENT_ENDPOINT = "fina_indicator_announcements"
_VALUATION_ENDPOINT = "valuation_partition"
_FORECAST_ENDPOINT = "forecast"


class SyncService:
    """Orchestrates provider fetches and repository writes.

    A trading day becomes a partition. All five endpoints for a day are
    fetched before anything is written, so a mid-partition failure never
    advances the data version. Completed partitions are recorded in
    ``sync_run`` and skipped on subsequent runs.
    """

    def __init__(
        self,
        provider: MarketDataProvider,
        repository: QuantRepository,
    ) -> None:
        self._provider = provider
        self._repository = repository

    # ------------------------------------------------------------------
    # Metadata
    # ------------------------------------------------------------------

    def sync_metadata(
        self,
        start: date = DEFAULT_SYNC_START,
        end: date | None = None,
    ) -> None:
        end = end or dt.date.today()
        self._sync_metadata(start, end, calendar_frame=None)

    def _sync_metadata(
        self,
        start: date,
        end: date,
        calendar_frame=None,
    ):
        self._sync_table("stock_basic", "security_master", self._fetch_stock_basic)
        self._sync_table("namechange", "raw_namechange", self._provider.name_changes)
        if calendar_frame is None:
            calendar_frame = self._provider.trade_calendar(start, end)
        self._sync_table(
            "trade_cal",
            "trade_calendar",
            lambda: calendar_frame,
        )
        return calendar_frame

    def _fetch_stock_basic(self):
        basic = self._provider.stock_basic()
        if basic is None or basic.empty:
            return basic
        frame = basic.copy()
        frame["is_current_st"] = (
            frame["name"].astype(str).str.upper().str.contains("ST", na=False)
        )
        frame["updated_at"] = dt.date.today()
        return frame

    def _sync_table(
        self, endpoint: str, table: str, fetch
    ) -> pd.DataFrame | None:
        run_id = self._repository.begin_sync_run(endpoint, {})
        try:
            frame = fetch()
            row_count = self._repository.upsert_frame(table, frame)
        except Exception as error:
            self._repository.finish_sync_run(run_id, "failed", 0, str(error))
            raise
        self._repository.finish_sync_run(run_id, "done", row_count)
        return frame

    def sync_industry_metadata(
        self,
        src: str = "SW2021",
        level: str = "L1",
    ) -> dict[str, int | str]:
        """Synchronize one level of point-in-time industry membership."""
        normalized_level = str(level).upper()
        classify = self._sync_table(
            "index_classify",
            "raw_industry_classify",
            lambda: self._with_updated_at(self._provider.industry_classify(src)),
        )
        codes: list[str] = []
        if classify is not None and not classify.empty:
            levels = classify.get("level", pd.Series(index=classify.index, dtype=object))
            selected = classify.loc[
                levels.astype(str).str.upper().eq(normalized_level)
            ]
            codes = sorted(
                selected["index_code"].dropna().astype(str).unique().tolist()
            )
        members = self._sync_table(
            "index_member_all",
            "raw_industry_member",
            lambda: self._fetch_industry_members(codes, normalized_level),
        )
        return {
            "src": src,
            "level": normalized_level,
            "classify_rows": 0 if classify is None else int(len(classify)),
            "member_rows": 0 if members is None else int(len(members)),
        }

    @staticmethod
    def _with_updated_at(frame: pd.DataFrame | None) -> pd.DataFrame:
        if frame is None or frame.empty:
            return pd.DataFrame() if frame is None else frame
        normalized = frame.copy()
        normalized["updated_at"] = dt.datetime.now()
        return normalized

    def _fetch_industry_members(
        self, index_codes: list[str], level: str
    ) -> pd.DataFrame:
        frames = [
            self._provider.industry_members(index_code, level, is_new)
            for index_code in index_codes
            for is_new in ("Y", "N")
        ]
        non_empty = [frame for frame in frames if frame is not None and not frame.empty]
        if not non_empty:
            return pd.DataFrame()
        combined = pd.concat(non_empty, ignore_index=True)
        combined = combined.drop_duplicates(
            subset=["index_code", "ts_code", "in_date"], keep="last"
        ).reset_index(drop=True)
        return self._with_updated_at(combined)

    def sync_corporate_actions(
        self,
        start: date,
        end: date,
        progress: Callable[[int, int, str], None] | None = None,
    ) -> None:
        """Fetch implemented dividends for every historical mainboard code."""
        codes = self._repository.mainboard_security_codes()
        completed = self._repository.completed_dividend_codes(start, end)
        total = len(codes)
        for index, ts_code in enumerate(codes, 1):
            if ts_code in completed:
                if progress is not None:
                    progress(index, total, ts_code)
                continue
            request = {
                "ts_code": ts_code,
                "start": start.strftime("%Y%m%d"),
                "end": end.strftime("%Y%m%d"),
            }
            run_id = self._repository.begin_sync_run("dividend", request)
            try:
                frame = self._provider.dividends(ts_code)
                frame = self._corporate_actions_in_window(frame, start, end)
                row_count = self._repository.upsert_frame(
                    "raw_dividend", frame
                )
            except Exception as error:
                self._repository.finish_sync_run(
                    run_id, "failed", 0, str(error)
                )
                raise QuantError(
                    f"dividend sync failed for {ts_code}: {error}"
                ) from error
            self._repository.finish_sync_run(run_id, "done", row_count)
            if progress is not None:
                progress(index, total, ts_code)

    @staticmethod
    def _corporate_actions_in_window(
        frame: pd.DataFrame | None, start: date, end: date
    ) -> pd.DataFrame:
        if frame is None or frame.empty:
            return pd.DataFrame()
        filtered = frame.loc[
            (frame["div_proc"] == "实施")
            & frame["record_date"].notna()
            & frame["ex_date"].notna()
        ].copy()
        in_window = pd.Series(False, index=filtered.index)
        for column in ("record_date", "ex_date", "pay_date", "div_listdate"):
            if column in filtered.columns:
                in_window |= filtered[column].map(
                    lambda value: value is not None
                    and not pd.isna(value)
                    and start <= value <= end
                )
        return (
            filtered.loc[in_window]
            .drop_duplicates(
                subset=["ts_code", "record_date", "ex_date"], keep="last"
            )
            .reset_index(drop=True)
        )

    # ------------------------------------------------------------------
    # Backfill and incremental sync
    # ------------------------------------------------------------------

    def backfill(self, start: date, end: date) -> None:
        calendar = self._sync_metadata(start, end, calendar_frame=None)
        if calendar is None or calendar.empty:
            return
        open_days = sorted(
            {
                day
                for day, is_open in zip(calendar["cal_date"], calendar["is_open"])
                if int(is_open) == 1
            }
        )
        completed = self._repository.completed_partition_dates(start, end)
        for day in open_days:
            if day in completed:
                continue
            self._sync_partition(day)
        self._sync_indexes(start, end)

    def sync_latest(self, end: date | None = None) -> None:
        end = end or dt.date.today()
        version = self._repository.data_version()
        if version == "empty":
            raise QuantError(
                "no daily data yet: run backfill before sync_latest"
            )
        start = dt.datetime.strptime(version, "%Y%m%d").date() + timedelta(days=1)
        if start > end:
            self.sync_metadata(start=DEFAULT_SYNC_START, end=end)
            return
        self.backfill(start, end)

    def sync_moneyflow(
        self,
        start: date,
        end: date,
        progress: Callable[[int, int, date], None] | None = None,
    ) -> None:
        """Backfill resumable daily order-size money-flow partitions."""
        dates = self._repository.load_trade_dates(start, end)
        completed = self._repository.completed_endpoint_dates(
            _MONEYFLOW_ENDPOINT, start, end
        )
        total = len(dates)
        for index, day in enumerate(dates, 1):
            if day not in completed:
                request = {"trade_date": day.strftime("%Y%m%d")}
                run_id = self._repository.begin_sync_run(
                    _MONEYFLOW_ENDPOINT, request
                )
                try:
                    frame = self._provider.moneyflow(day)
                    if frame is None or frame.empty:
                        self._repository.finish_sync_run(
                            run_id, "skipped", 0, "moneyflow data unavailable"
                        )
                    else:
                        row_count = self._repository.upsert_frame(
                            "raw_moneyflow", frame
                        )
                        self._repository.finish_sync_run(
                            run_id, "done", row_count
                        )
                except Exception as error:
                    self._repository.finish_sync_run(
                        run_id, "failed", 0, str(error)
                    )
                    raise QuantError(
                        f"moneyflow sync failed for {day.strftime('%Y%m%d')}: {error}"
                    ) from error
            if progress is not None:
                progress(index, total, day)

    def sync_financial_indicators(
        self,
        start: date,
        end: date,
        progress: Callable[[int, int, str], None] | None = None,
    ) -> None:
        """Backfill indicators by *report period*, resumable by security."""
        codes = self._repository.mainboard_security_codes()
        completed = self._repository.completed_endpoint_codes(
            _FINA_INDICATOR_ENDPOINT, start, end
        )
        total = len(codes)
        for index, ts_code in enumerate(codes, 1):
            if ts_code not in completed:
                request = {
                    "ts_code": ts_code,
                    "start": start.strftime("%Y%m%d"),
                    "end": end.strftime("%Y%m%d"),
                }
                run_id = self._repository.begin_sync_run(
                    _FINA_INDICATOR_ENDPOINT, request
                )
                try:
                    frame = self._provider.financial_indicators(
                        ts_code, start, end
                    )
                    if frame is not None and not frame.empty:
                        frame = frame.loc[
                            frame["ann_date"].notna()
                            & frame["end_date"].notna()
                            & frame["ann_date"].le(end)
                            & frame["end_date"].le(frame["ann_date"])
                        ].copy()
                    row_count = self._repository.upsert_frame(
                        "raw_fina_indicator", frame
                    )
                except Exception as error:
                    self._repository.finish_sync_run(
                        run_id, "failed", 0, str(error)
                    )
                    raise QuantError(
                        f"financial indicator sync failed for {ts_code}: {error}"
                    ) from error
                self._repository.finish_sync_run(run_id, "done", row_count)
            if progress is not None:
                progress(index, total, ts_code)

    def sync_financial_announcements(
        self,
        start: date,
        end: date,
        progress: Callable[[int, int, str], None] | None = None,
    ) -> None:
        """Catch up new announcements, not reports whose periods end in this window.

        Tushare ``fina_indicator`` start/end parameters select *report periods*.
        Querying only the announcement window would miss, for example, June
        financial statements announced in August. A five-year report-period
        lookback covers ordinary filings and recent restatements in one API
        chunk per stock; older restatements remain a documented limitation.
        """
        if start > end:
            raise QuantError("financial announcement start must not exceed end")
        report_start = date(start.year - 5, 1, 1)
        codes = self._repository.mainboard_security_codes()
        completed = self._repository.completed_endpoint_codes(
            _FINA_ANNOUNCEMENT_ENDPOINT, start, end
        )
        total = len(codes)
        for index, ts_code in enumerate(codes, 1):
            if ts_code not in completed:
                request = {
                    "ts_code": ts_code,
                    "start": start.strftime("%Y%m%d"),
                    "end": end.strftime("%Y%m%d"),
                    "report_start": report_start.strftime("%Y%m%d"),
                }
                run_id = self._repository.begin_sync_run(
                    _FINA_ANNOUNCEMENT_ENDPOINT, request
                )
                try:
                    frame = self._provider.financial_indicators(
                        ts_code, report_start, end
                    )
                    if frame is not None and not frame.empty:
                        frame = frame.loc[
                            frame["ann_date"].notna()
                            & frame["end_date"].notna()
                            & frame["ann_date"].between(start, end)
                            & frame["end_date"].le(frame["ann_date"])
                        ].copy()
                    row_count = self._repository.upsert_frame(
                        "raw_fina_indicator", frame
                    )
                except Exception as error:
                    self._repository.finish_sync_run(
                        run_id, "failed", 0, str(error)
                    )
                    raise QuantError(
                        f"financial announcement sync failed for {ts_code}: {error}"
                    ) from error
                self._repository.finish_sync_run(run_id, "done", row_count)
            if progress is not None:
                progress(index, total, ts_code)

    def sync_daily_valuation(
        self,
        start: date,
        end: date,
        progress: Callable[[int, int, date], None] | None = None,
    ) -> None:
        """Backfill daily valuation partitions independently of daily bars."""
        dates = self._repository.load_trade_dates(start, end)
        completed = self._repository.completed_endpoint_dates(
            _VALUATION_ENDPOINT, start, end
        )
        total = len(dates)
        for index, day in enumerate(dates, 1):
            if day not in completed:
                request = {"trade_date": day.strftime("%Y%m%d")}
                run_id = self._repository.begin_sync_run(
                    _VALUATION_ENDPOINT, request
                )
                try:
                    frame = self._provider.daily_valuation(day)
                    if frame is None or frame.empty:
                        self._repository.finish_sync_run(
                            run_id, "skipped", 0, "valuation data unavailable"
                        )
                    else:
                        row_count = self._repository.upsert_frame(
                            "raw_daily_valuation", frame
                        )
                        self._repository.finish_sync_run(run_id, "done", row_count)
                except Exception as error:
                    self._repository.finish_sync_run(
                        run_id, "failed", 0, str(error)
                    )
                    raise QuantError(
                        f"valuation sync failed for {day.strftime('%Y%m%d')}: {error}"
                    ) from error
            if progress is not None:
                progress(index, total, day)

    def sync_forecasts(
        self,
        start: date,
        end: date,
        progress: Callable[[int, int, str], None] | None = None,
    ) -> None:
        """Backfill announcement-dated earnings forecasts by security."""
        codes = self._repository.mainboard_security_codes()
        completed = self._repository.completed_endpoint_codes(
            _FORECAST_ENDPOINT, start, end
        )
        total = len(codes)
        for index, ts_code in enumerate(codes, 1):
            if ts_code not in completed:
                request = {
                    "ts_code": ts_code,
                    "start": start.strftime("%Y%m%d"),
                    "end": end.strftime("%Y%m%d"),
                }
                run_id = self._repository.begin_sync_run(_FORECAST_ENDPOINT, request)
                try:
                    frame = self._provider.forecasts(ts_code, start, end)
                    if frame is not None and not frame.empty:
                        frame = frame.loc[
                            frame.ann_date.notna()
                            & frame.end_date.notna()
                            & frame.ann_date.between(start, end)
                        ].copy()
                    row_count = self._repository.upsert_frame("raw_forecast", frame)
                except Exception as error:
                    self._repository.finish_sync_run(run_id, "failed", 0, str(error))
                    raise QuantError(
                        f"forecast sync failed for {ts_code}: {error}"
                    ) from error
                self._repository.finish_sync_run(run_id, "done", row_count)
            if progress is not None:
                progress(index, total, ts_code)

    def _sync_partition(self, day: date) -> None:
        request = {"trade_date": day.strftime("%Y%m%d")}
        run_id = self._repository.begin_sync_run(_PARTITION_ENDPOINT, request)
        try:
            daily = self._provider.daily(day)
            if daily is None or daily.empty:
                # The day's daily bars are not published yet (Tushare updates
                # after market close). Mark skipped, not done, so a later
                # sync retries the partition instead of leaving a permanent
                # gap in the raw_daily history.
                self._repository.finish_sync_run(
                    run_id, "skipped", 0, "daily data not published yet"
                )
                return
            adjustment = self._provider.adj_factor(day)
            basic = self._provider.daily_basic(day)
            limits = self._provider.stock_limits(day)
            suspensions = self._provider.suspensions(day)
            row_count = sum(
                (
                    self._repository.upsert_frame("raw_daily", daily),
                    self._repository.upsert_frame("raw_adj_factor", adjustment),
                    self._repository.upsert_frame("raw_daily_basic", basic),
                    self._repository.upsert_frame("raw_stk_limit", limits),
                    self._repository.upsert_frame("raw_suspend", suspensions),
                )
            )
        except Exception as error:
            self._repository.finish_sync_run(run_id, "failed", 0, str(error))
            raise QuantError(
                f"daily partition {day.strftime('%Y%m%d')} failed: {error}"
            ) from error
        self._repository.finish_sync_run(run_id, "done", row_count)

    def _sync_indexes(self, start: date, end: date) -> None:
        for ts_code in DEFAULT_INDEX_CODES:
            self._sync_table(
                "index_daily",
                "raw_index_daily",
                lambda code=ts_code: self._provider.index_daily(code, start, end),
            )
