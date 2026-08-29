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

    def _sync_table(self, endpoint: str, table: str, fetch) -> None:
        run_id = self._repository.begin_sync_run(endpoint, {})
        try:
            frame = fetch()
            row_count = self._repository.upsert_frame(table, frame)
        except Exception as error:
            self._repository.finish_sync_run(run_id, "failed", 0, str(error))
            raise
        self._repository.finish_sync_run(run_id, "done", row_count)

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
