from __future__ import annotations

import asyncio
import sqlite3
from collections.abc import Mapping
from contextlib import closing
from datetime import date, datetime
from math import isclose, isfinite
from pathlib import Path
from typing import Annotated, Any

from pydantic import (
    AfterValidator,
    BeforeValidator,
    ConfigDict,
    JsonValue,
    PlainSerializer,
    model_validator,
)

from . import data_fetcher, portfolio
from .research_models import QualityGate, SourceStamp, StrictModel


SOURCE_PRIORITY = {
    "exchange_disclosure": 100,
    "company_report": 95,
    "regulator": 95,
    "structured_market_data": 90,
    "mainstream_financial_media": 60,
    "other_media": 30,
}

MARKET_MAX_AGE_DAYS = 7
FUNDAMENTALS_MAX_AGE_DAYS = 180
_QUARTER_ENDS = {(3, 31), (6, 30), (9, 30), (12, 31)}
_FINANCIAL_METRICS = ("roe", "net_margin", "debt_ratio", "revenue", "net_profit")


class FrozenDict(dict):
    """可正常序列化、但禁止原地变更的递归字典。"""

    @staticmethod
    def _immutable(*args, **kwargs):
        raise TypeError("frozen dictionary cannot be modified")

    __setitem__ = _immutable
    __delitem__ = _immutable
    clear = _immutable
    pop = _immutable
    popitem = _immutable
    setdefault = _immutable
    update = _immutable
    __ior__ = _immutable


def _deep_freeze(value: Any) -> Any:
    if isinstance(value, FrozenDict):
        return value
    if isinstance(value, Mapping):
        return FrozenDict({key: _deep_freeze(item) for key, item in value.items()})
    if isinstance(value, (list, tuple)):
        return tuple(_deep_freeze(item) for item in value)
    if isinstance(value, (set, frozenset)):
        return frozenset(_deep_freeze(item) for item in value)
    return value


def _as_list(value: Any) -> list:
    return list(value)


def _json_compatible_input(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {key: _json_compatible_input(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_compatible_input(item) for item in value]
    return value


JsonFact = Annotated[
    JsonValue,
    BeforeValidator(_json_compatible_input),
    AfterValidator(_deep_freeze),
    PlainSerializer(_json_compatible_input, return_type=JsonValue),
]
FrozenMapping = Annotated[
    dict[str, JsonValue],
    BeforeValidator(_json_compatible_input),
    AfterValidator(_deep_freeze),
    PlainSerializer(_json_compatible_input, return_type=dict),
]
FrozenMappingList = Annotated[
    list[FrozenMapping],
    BeforeValidator(_json_compatible_input),
    AfterValidator(_deep_freeze),
    PlainSerializer(_as_list, return_type=list),
]
FrozenSourceList = Annotated[
    list[SourceStamp],
    AfterValidator(_deep_freeze),
    PlainSerializer(_as_list, return_type=list),
]
FrozenStringList = Annotated[
    list[str],
    AfterValidator(_deep_freeze),
    PlainSerializer(_as_list, return_type=list),
]


class SourcedFact(StrictModel):
    value: JsonFact
    source_category: str
    source_name: str
    as_of: str
    url: str = ""
    fetched_at: datetime

    @model_validator(mode="after")
    def validate_source_metadata(self):
        if self.source_category not in SOURCE_PRIORITY:
            raise ValueError("unsupported source category")
        source_parts = self.source_name.split(":")
        if len(source_parts) != 3 or any(not part.strip() for part in source_parts):
            raise ValueError("source name must be <block>:<source_category>:<source_id>")
        if source_parts[1] != self.source_category:
            raise ValueError("source name category must match source_category")
        if not _datetime_is_aware(self.fetched_at):
            raise ValueError("fetched_at must be timezone-aware")
        return self


def _is_missing(value: Any) -> bool:
    return value is None or (isinstance(value, str) and not value.strip())


def _is_valid_latest_price(value: Any) -> bool:
    return type(value) in {int, float} and isfinite(value) and value > 0


def _parse_iso_date(value: Any) -> date | None:
    if not isinstance(value, str):
        return None
    try:
        return date.fromisoformat(value)
    except ValueError:
        return None


def _is_valid_number(value: Any, *, allow_zero: bool = False) -> bool:
    if type(value) not in {int, float} or not isfinite(value):
        return False
    return value >= 0 if allow_zero else value > 0


def _parse_financial_number(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return None
    return parsed if isfinite(parsed) else None


def _kline_is_valid(kline: list[dict], captured_date: date) -> bool:
    previous_date: date | None = None
    for bar in kline:
        if not isinstance(bar, Mapping):
            return False
        bar_date = _parse_iso_date(bar.get("date"))
        if bar_date is None or bar_date > captured_date:
            return False
        if previous_date is not None and bar_date <= previous_date:
            return False
        previous_date = bar_date

        prices = [bar.get(field) for field in ("open", "high", "low", "close")]
        if not all(_is_valid_number(value) for value in prices):
            return False
        if not _is_valid_number(bar.get("volume"), allow_zero=True):
            return False
        open_price, high, low, close = prices
        if not (low <= open_price <= high and low <= close <= high):
            return False
    return True


def _financial_periods(snapshot: ResearchSnapshot) -> tuple[list[date], bool]:
    raw_periods = snapshot.fundamentals.get("periods", [])
    if not isinstance(raw_periods, (list, tuple)) or not raw_periods:
        return [], False
    parsed: list[date] = []
    for period in raw_periods:
        if not isinstance(period, Mapping):
            return [], False
        period_date = _parse_iso_date(period.get("period"))
        if period_date is None or period_date > snapshot.captured_at.date():
            return [], False
        metric_values = {
            metric: _parse_financial_number(period.get(metric))
            for metric in _FINANCIAL_METRICS
        }
        if any(value is None for value in metric_values.values()):
            return [], False
        if metric_values["debt_ratio"] < 0:
            return [], False
        parsed.append(period_date)
    if len(parsed) != len(set(parsed)):
        return [], False
    if any(current <= following for current, following in zip(parsed, parsed[1:])):
        return [], False
    fundamentals_as_of = _parse_iso_date(snapshot.fundamentals.get("as_of"))
    if fundamentals_as_of != parsed[0]:
        return [], False
    return parsed, True


def _has_long_financial_history(periods: list[date]) -> bool:
    quarter_count = sum((value.month, value.day) in _QUARTER_ENDS for value in periods)
    annual_count = sum((value.month, value.day) == (12, 31) for value in periods)
    return quarter_count >= 8 or annual_count >= 3


def _datetime_is_aware(value: datetime) -> bool:
    return value.tzinfo is not None and value.utcoffset() is not None


def _source_is_valid(
    source: SourceStamp,
    block: str,
    snapshot: ResearchSnapshot,
) -> bool:
    name_parts = source.name.split(":")
    if (
        len(name_parts) != 3
        or any(not part.strip() for part in name_parts)
        or name_parts[0] != block
        or name_parts[1] not in SOURCE_PRIORITY
    ):
        return False
    source_date = _parse_iso_date(source.as_of)
    captured_at = snapshot.captured_at
    if source_date is None or source_date > captured_at.date():
        return False
    if not _datetime_is_aware(captured_at) or not _datetime_is_aware(source.fetched_at):
        return False
    if source_date > source.fetched_at.date():
        return False
    if source.fetched_at > captured_at:
        return False
    if block == "kline" and source.as_of != snapshot.price.get("as_of"):
        return False
    if block == "fundamentals" and source.as_of != snapshot.fundamentals.get("as_of"):
        return False
    return True


def merge_sourced_fact(
    field_name: str,
    current: SourcedFact | dict[str, Any] | None,
    incoming: SourcedFact | dict[str, Any],
    conflicts: list[str],
) -> SourcedFact | dict[str, Any]:
    """按来源等级合并事实；同等级分歧保留原值并记录冲突。"""
    if current is None:
        return incoming
    current_category = _fact_value(current, "source_category")
    incoming_category = _fact_value(incoming, "source_category")
    current_priority = SOURCE_PRIORITY.get(current_category, 0)
    incoming_priority = SOURCE_PRIORITY.get(incoming_category, 0)
    if incoming_priority > current_priority:
        return incoming
    current_value = _fact_value(current, "value")
    incoming_value = _fact_value(incoming, "value")
    if incoming_priority == current_priority and incoming_value != current_value:
        conflicts.append(
            f"{field_name}: {_fact_value(current, 'source_name')} vs "
            f"{_fact_value(incoming, 'source_name')}"
        )
    return current


def _fact_value(fact: SourcedFact | dict[str, Any], field: str) -> Any:
    return fact[field] if isinstance(fact, dict) else getattr(fact, field)


def _merge_candidates(
    block: str,
    candidates: list[SourcedFact],
    conflicts: list[str],
) -> SourcedFact:
    if not candidates:
        raise ValueError(f"{block} requires at least one sourced candidate")
    selected: SourcedFact | dict[str, Any] | None = None
    for candidate in candidates:
        selected = merge_sourced_fact(block, selected, candidate, conflicts)
    if not isinstance(selected, SourcedFact):
        raise TypeError("candidate merge must return a SourcedFact")
    return selected


class ResearchSnapshot(StrictModel):
    model_config = ConfigDict(extra="forbid")

    code: str
    name: str
    price: FrozenMapping
    kline: FrozenMappingList
    fundamentals: FrozenMapping
    valuation: FrozenMapping
    industry_macro: FrozenMapping
    news_events: FrozenMappingList
    portfolio: FrozenMapping
    risk_profile: str
    sources: FrozenSourceList
    data_conflicts: FrozenStringList
    captured_at: datetime

    def evaluate_quality(self) -> QualityGate:
        return evaluate_quality(self)


def evaluate_quality(snapshot: ResearchSnapshot) -> QualityGate:
    missing_items: list[str] = []
    stale_items: list[str] = []
    conflicts = list(snapshot.data_conflicts)
    captured_date = snapshot.captured_at.date()

    if len(snapshot.code) != 6 or not snapshot.code.isdigit() or _is_missing(snapshot.name):
        missing_items.append("stock_identity")

    price_value = snapshot.price.get("price")
    price_date = _parse_iso_date(snapshot.price.get("as_of"))
    if not _is_valid_latest_price(price_value) or price_date is None or price_date > captured_date:
        missing_items.append("latest_price")
    elif (captured_date - price_date).days > MARKET_MAX_AGE_DAYS:
        stale_items.append("latest_price")

    if len(snapshot.kline) < 120:
        missing_items.append("kline_120")
    kline_valid = _kline_is_valid(snapshot.kline, captured_date) if snapshot.kline else True
    if not kline_valid:
        missing_items.append("kline_integrity")
    elif snapshot.kline and price_date is not None and _is_valid_latest_price(price_value):
        latest_bar = snapshot.kline[-1]
        if latest_bar.get("date") != snapshot.price.get("as_of") or not isclose(
            latest_bar.get("close"),
            price_value,
            rel_tol=1e-9,
            abs_tol=1e-6,
        ):
            conflicts.append("latest_price_vs_kline")

    fundamentals_date = _parse_iso_date(snapshot.fundamentals.get("as_of"))
    if fundamentals_date is None or fundamentals_date > captured_date:
        missing_items.append("fundamentals_as_of")
    elif (captured_date - fundamentals_date).days > FUNDAMENTALS_MAX_AGE_DAYS:
        stale_items.append("fundamentals_as_of")

    financial_periods, financial_periods_valid = _financial_periods(snapshot)
    if not financial_periods_valid:
        missing_items.append("fundamentals_periods")

    fact_blocks = {
        "identity": bool(snapshot.code.strip() or snapshot.name.strip()),
        "kline": bool(snapshot.kline),
        "fundamentals": bool(snapshot.fundamentals),
        "valuation": bool(snapshot.valuation),
        "industry_macro": bool(snapshot.industry_macro),
        "news_events": bool(snapshot.news_events),
        "portfolio": bool(snapshot.portfolio),
    }
    for block, required in fact_blocks.items():
        if not required:
            continue
        matching_sources = [
            source
            for source in snapshot.sources
            if source.name.startswith(f"{block}:")
        ]
        if not any(_source_is_valid(source, block, snapshot) for source in matching_sources):
            missing_items.append(f"source_{block}")

    blocked_horizons: list[str] = []
    score = 100 - 25 * len(missing_items) - 20 * len(conflicts) - 15 * len(stale_items)
    passed = not missing_items and not stale_items and not conflicts
    if not passed:
        blocked_horizons = ["short", "medium", "long"]
    elif not _has_long_financial_history(financial_periods):
        blocked_horizons = ["long"]
        score -= 10

    return QualityGate(
        passed=passed,
        score=max(0, score),
        missing_items=missing_items,
        stale_items=stale_items,
        conflicts=conflicts,
        blocked_horizons=blocked_horizons,
    )


class ProjectDataProvider:
    def __init__(self, db_path: str | Path):
        self.db_path = Path(db_path)

    @staticmethod
    def _normalise_code(code: str) -> str:
        clean = code.strip()
        if clean[:2].lower() in {"sh", "sz", "bj"}:
            clean = clean[2:].lstrip(".")
        return clean

    def load_identity(self, code: str) -> dict:
        clean_code = self._normalise_code(code)
        database_uri = f"{self.db_path.resolve().as_uri()}?mode=ro"
        try:
            with closing(sqlite3.connect(database_uri, uri=True)) as connection:
                row = connection.execute(
                    "SELECT name FROM stock_list "
                    "WHERE REPLACE(REPLACE(REPLACE(REPLACE(LOWER(code), '.', ''), "
                    "'sh', ''), 'sz', ''), 'bj', '') = ? LIMIT 1",
                    (clean_code,),
                ).fetchone()
        except sqlite3.Error:
            return {"code": clean_code, "name": ""}
        if row is None:
            return {"code": clean_code, "name": ""}
        return {"code": clean_code, "name": row[0]}

    def load_kline(self, code: str) -> list[dict]:
        return data_fetcher.get_kline(self._normalise_code(code), days=500)

    def load_fundamentals(self, code: str) -> dict:
        return data_fetcher.get_financial_history(
            self._normalise_code(code),
            periods=12,
        )

    def load_portfolio(self, code: str) -> dict:
        clean_code = self._normalise_code(code)
        positions = portfolio.get_portfolio().get("positions", [])
        return next(
            (
                position
                for position in positions
                if self._normalise_code(str(position.get("code", ""))) == clean_code
            ),
            {},
        )

    def load_identity_candidates(self, code: str) -> list[SourcedFact]:
        identity = self.load_identity(code)
        fetched_at = datetime.now().astimezone()
        try:
            identity_as_of = datetime.fromtimestamp(
                self.db_path.stat().st_mtime
            ).astimezone().date().isoformat()
        except OSError:
            identity_as_of = ""
        return [
            SourcedFact(
                value=identity,
                source_category="structured_market_data",
                source_name="identity:structured_market_data:local_sqlite_stock_list",
                as_of=identity_as_of,
                fetched_at=fetched_at,
            )
        ]

    def load_kline_candidates(self, code: str) -> list[SourcedFact]:
        result = data_fetcher.get_kline_with_source(self._normalise_code(code), days=500)
        return [
            SourcedFact(
                value=result["data"],
                source_category=result["source_category"],
                source_name=f"kline:{result['source_category']}:{result['source_id']}",
                as_of=result["as_of"],
                fetched_at=result["fetched_at"],
            )
        ]

    def load_fundamentals_candidates(self, code: str) -> list[SourcedFact]:
        fundamentals = self.load_fundamentals(code)
        fetched_at = datetime.now().astimezone()
        return [
            SourcedFact(
                value=fundamentals,
                source_category="structured_market_data",
                source_name=(
                    "fundamentals:structured_market_data:"
                    "akshare_em_financial_analysis_and_balance_sheet"
                ),
                as_of=str(fundamentals.get("as_of") or ""),
                fetched_at=fetched_at,
            )
        ]

    def load_portfolio_candidates(self, code: str) -> list[SourcedFact]:
        portfolio_data = self.load_portfolio(code)
        fetched_at = datetime.now().astimezone()
        return [
            SourcedFact(
                value=portfolio_data,
                source_category="structured_market_data",
                source_name="portfolio:structured_market_data:local_state",
                as_of=fetched_at.date().isoformat(),
                fetched_at=fetched_at,
            )
        ]

    async def build_snapshot(
        self,
        code: str,
        risk_profile: str = "balanced",
    ) -> ResearchSnapshot:
        candidate_groups = await asyncio.gather(
            asyncio.to_thread(self.load_identity_candidates, code),
            asyncio.to_thread(self.load_kline_candidates, code),
            asyncio.to_thread(self.load_fundamentals_candidates, code),
            asyncio.to_thread(self.load_portfolio_candidates, code),
        )
        conflicts: list[str] = []
        identity_fact, kline_fact, fundamentals_fact, portfolio_fact = (
            _merge_candidates(block, candidates, conflicts)
            for block, candidates in zip(
                ("identity", "kline", "fundamentals", "portfolio"),
                candidate_groups,
                strict=True,
            )
        )
        identity = identity_fact.value
        kline = kline_fact.value
        fundamentals = fundamentals_fact.value
        portfolio_data = portfolio_fact.value
        captured_at = datetime.now().astimezone()
        latest_kline = kline[-1] if kline else {}
        price_as_of = str(latest_kline.get("date") or "")
        sources = [
            SourceStamp(
                name=identity_fact.source_name,
                as_of=identity_fact.as_of,
                fetched_at=identity_fact.fetched_at,
                url=identity_fact.url,
            ),
            SourceStamp(
                name=kline_fact.source_name,
                as_of=kline_fact.as_of,
                fetched_at=kline_fact.fetched_at,
                url=kline_fact.url,
            ),
            SourceStamp(
                name=fundamentals_fact.source_name,
                as_of=fundamentals_fact.as_of,
                fetched_at=fundamentals_fact.fetched_at,
                url=fundamentals_fact.url,
            ),
            SourceStamp(
                name=portfolio_fact.source_name,
                as_of=portfolio_fact.as_of,
                fetched_at=portfolio_fact.fetched_at,
                url=portfolio_fact.url,
            ),
        ]
        return ResearchSnapshot(
            code=str(identity.get("code") or self._normalise_code(code)),
            name=str(identity.get("name") or ""),
            price={"price": latest_kline.get("close"), "as_of": price_as_of},
            kline=kline,
            fundamentals=fundamentals,
            valuation={},
            industry_macro={},
            news_events=[],
            portfolio=portfolio_data,
            risk_profile=risk_profile,
            sources=sources,
            data_conflicts=conflicts,
            captured_at=captured_at,
        )
