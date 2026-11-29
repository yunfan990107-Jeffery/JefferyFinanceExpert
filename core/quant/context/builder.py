"""Build and cache market and industry context states."""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass
from datetime import date, timedelta

import pandas as pd

from core.quant.context.industry import IndustryContextSpec, compute_industry_state
from core.quant.context.market import compute_market_state
from core.quant.context.models import MarketContextSpec
from core.quant.errors import QuantError


BARS_DIGEST_COLUMNS = [
    "ts_code",
    "trade_date",
    "continuous_close",
    "close",
    "amount_yuan",
    "turnover_rate_f",
    "free_share",
    "is_tradable",
    "down_limit",
]
MEMBERSHIP_DIGEST_COLUMNS = ["ts_code", "trade_date", "index_code"]
CONTEXT_FEATURE_LOOKBACK = 60


@dataclass(frozen=True)
class ContextBuildResult:
    data_signature: str
    market_rows_written: int
    industry_rows_written: int
    quality_warnings: tuple[str, ...] = ()


class ContextBuilder:
    def __init__(
        self,
        repository,
        market_spec: MarketContextSpec = MarketContextSpec(),
        industry_spec: IndustryContextSpec = IndustryContextSpec(),
        universe_id: str = "mainboard",
    ) -> None:
        self._repository = repository
        self._market_spec = market_spec
        self._industry_spec = industry_spec
        self._universe_id = universe_id

    def build(
        self, start: date, end: date, *, force: bool = False
    ) -> ContextBuildResult:
        if start > end:
            raise QuantError("context build start must be <= end")

        universe_codes = sorted(self._repository.mainboard_security_codes())
        warmup_start = self._warmup_start(start)
        bars = self._repository.load_context_bars(warmup_start, end, universe_codes)
        membership = self._repository.load_industry_membership(warmup_start, end)
        if bars.empty:
            raise QuantError("no context bars available for requested range")

        requested_bars = _within_requested_range(bars, start, end)
        requested_membership = _within_requested_range(membership, start, end)

        data_signature = self._signature(
            start,
            end,
            universe_codes,
            bars_digest=_digest_frame(
                bars,
                BARS_DIGEST_COLUMNS,
                sort_by=["ts_code", "trade_date"],
                label="context bars",
            ),
            membership_digest=_digest_frame(
                membership,
                MEMBERSHIP_DIGEST_COLUMNS,
                sort_by=["index_code", "trade_date", "ts_code"],
                label="industry membership",
            ),
        )
        expected_market_dates = _date_set(requested_bars, "trade_date")
        expected_industry_keys = _industry_key_set(requested_membership)
        if not force and self._cache_complete(
            start,
            end,
            data_signature,
            expected_market_dates,
            expected_industry_keys,
        ):
            warnings = self._quality_warnings(
                self._repository.load_market_states(
                    start, end, self._market_spec.version
                ),
                self._repository.load_industry_states(
                    start, end, self._industry_spec.version
                ),
            )
            return ContextBuildResult(data_signature, 0, 0, warnings)

        market_state = compute_market_state(bars, self._market_spec)
        if market_state.empty:
            raise QuantError("market context calculation produced no rows")
        industry_state = compute_industry_state(
            bars,
            membership,
            market_state,
            self._industry_spec,
        )
        market_state = _within_requested_range(market_state, start, end)
        industry_state = _within_requested_range(industry_state, start, end)

        market_state = self._with_metadata(market_state, self._market_spec.version)
        industry_state = self._with_metadata(
            industry_state, self._industry_spec.version
        )
        market_state["data_signature"] = data_signature
        industry_state["data_signature"] = data_signature

        market_rows = self._repository.save_market_states(market_state)
        industry_rows = self._repository.save_industry_states(industry_state)
        warnings = self._quality_warnings(market_state, industry_state)
        return ContextBuildResult(data_signature, market_rows, industry_rows, warnings)

    def _warmup_start(self, start: date) -> date:
        if not hasattr(self._repository, "load_trade_dates"):
            return start
        sessions = self._market_spec.percentile_window + CONTEXT_FEATURE_LOOKBACK
        search_start = start - timedelta(days=max(730, sessions * 4))
        prior_dates = self._repository.load_trade_dates(
            search_start, start - timedelta(days=1)
        )
        if not prior_dates:
            return start
        return prior_dates[-sessions] if len(prior_dates) >= sessions else prior_dates[0]

    def _signature(
        self,
        start: date,
        end: date,
        universe_codes: list[str],
        *,
        bars_digest: str,
        membership_digest: str,
    ) -> str:
        payload = {
            "data_version": self._repository.data_version(),
            "start": start.isoformat(),
            "end": end.isoformat(),
            "universe_id": self._universe_id,
            "universe_codes": list(universe_codes),
            "market_spec": asdict(self._market_spec),
            "industry_spec": asdict(self._industry_spec),
            "bars_digest": bars_digest,
            "membership_digest": membership_digest,
        }
        encoded = json.dumps(
            payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False
        )
        return hashlib.sha256(encoded.encode("utf-8")).hexdigest()

    def _cache_complete(
        self,
        start: date,
        end: date,
        data_signature: str,
        expected_market_dates: set[date],
        expected_industry_keys: set[tuple[str, date]],
    ) -> bool:
        market = self._repository.load_market_states(
            start, end, self._market_spec.version
        )
        industry = self._repository.load_industry_states(
            start, end, self._industry_spec.version
        )
        return _market_cache_matches(
            market,
            data_signature,
            self._universe_id,
            expected_market_dates,
        ) and _industry_cache_matches(
            industry,
            data_signature,
            self._universe_id,
            expected_industry_keys,
        )

    def _with_metadata(self, frame: pd.DataFrame, feature_version: str) -> pd.DataFrame:
        out = frame.copy(deep=True)
        out["universe_id"] = self._universe_id
        out["feature_version"] = feature_version
        return out

    @staticmethod
    def _quality_warnings(
        market_state: pd.DataFrame,
        industry_state: pd.DataFrame,
    ) -> tuple[str, ...]:
        warnings: list[str] = []
        for label, frame in (
            ("market", market_state),
            ("industry", industry_state),
        ):
            if frame.empty or "quality_status" not in frame.columns:
                continue
            counts = frame.loc[
                frame["quality_status"].notna() & frame["quality_status"].ne("ok"),
                "quality_status",
            ].value_counts(sort=False)
            for status, count in counts.items():
                warnings.append(f"{label}: {status} rows={int(count)}")
        return tuple(warnings)


def _date_set(frame: pd.DataFrame, column: str) -> set[date]:
    if frame.empty or column not in frame.columns:
        return set()
    return {pd.Timestamp(value).date() for value in frame[column].dropna()}


def _within_requested_range(
    frame: pd.DataFrame, start: date, end: date
) -> pd.DataFrame:
    if frame.empty or "trade_date" not in frame.columns:
        return frame.copy(deep=True)
    days = pd.to_datetime(frame["trade_date"]).dt.date
    return frame.loc[(days >= start) & (days <= end)].copy().reset_index(drop=True)


def _industry_key_set(frame: pd.DataFrame) -> set[tuple[str, date]]:
    if frame.empty or not {"index_code", "trade_date"}.issubset(frame.columns):
        return set()
    return {
        (str(row.index_code), pd.Timestamp(row.trade_date).date())
        for row in frame[["index_code", "trade_date"]]
        .dropna()
        .drop_duplicates()
        .itertuples(index=False)
    }


def _digest_frame(
    frame: pd.DataFrame,
    columns: list[str],
    *,
    sort_by: list[str],
    label: str,
) -> str:
    missing = [column for column in columns if column not in frame.columns]
    if missing:
        raise QuantError(f"{label} missing signature columns: {missing}")
    normalized = frame.loc[:, columns].copy(deep=True)
    normalized["trade_date"] = (
        pd.to_datetime(normalized["trade_date"]).dt.normalize().dt.strftime("%Y-%m-%d")
    )
    normalized = normalized.sort_values(sort_by, kind="mergesort").reset_index(
        drop=True
    )

    digest = hashlib.sha256()
    digest.update(
        json.dumps(columns, sort_keys=True, separators=(",", ":")).encode("utf-8")
    )
    row_hashes = pd.util.hash_pandas_object(
        normalized,
        index=False,
        categorize=True,
    )
    digest.update(row_hashes.to_numpy(dtype="uint64", copy=False).tobytes())
    return digest.hexdigest()


def _market_cache_matches(
    frame: pd.DataFrame,
    data_signature: str,
    universe_id: str,
    expected_dates: set[date],
) -> bool:
    if frame.empty:
        return not expected_dates
    required = {"trade_date", "universe_id", "data_signature"}
    if not required.issubset(frame.columns):
        return False
    relevant = frame[
        frame["universe_id"].eq(universe_id)
        & frame["data_signature"].eq(data_signature)
    ]
    return _date_set(relevant, "trade_date") == expected_dates


def _industry_cache_matches(
    frame: pd.DataFrame,
    data_signature: str,
    universe_id: str,
    expected_keys: set[tuple[str, date]],
) -> bool:
    if frame.empty:
        return not expected_keys
    required = {"index_code", "trade_date", "universe_id", "data_signature"}
    if not required.issubset(frame.columns):
        return False
    relevant = frame[
        frame["universe_id"].eq(universe_id)
        & frame["data_signature"].eq(data_signature)
    ]
    return _industry_key_set(relevant) == expected_keys
