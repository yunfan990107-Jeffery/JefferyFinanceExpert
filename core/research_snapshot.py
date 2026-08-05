from __future__ import annotations

import asyncio
import sqlite3
from datetime import date, datetime
from math import isfinite
from pathlib import Path
from typing import Any

from pydantic import ConfigDict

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


def _is_missing(value: Any) -> bool:
    return value is None or (isinstance(value, str) and not value.strip())


def _is_valid_latest_price(value: Any) -> bool:
    return type(value) in {int, float} and isfinite(value) and value > 0


def _is_valid_iso_date(value: Any) -> bool:
    if not isinstance(value, str):
        return False
    try:
        date.fromisoformat(value)
    except ValueError:
        return False
    return True


def merge_sourced_fact(
    field_name: str,
    current: dict[str, Any] | None,
    incoming: dict[str, Any],
    conflicts: list[str],
) -> dict[str, Any]:
    """按来源等级合并事实；同等级分歧保留原值并记录冲突。"""
    if current is None:
        return incoming
    current_priority = SOURCE_PRIORITY.get(current["source_category"], 0)
    incoming_priority = SOURCE_PRIORITY.get(incoming["source_category"], 0)
    if incoming_priority > current_priority:
        return incoming
    if incoming_priority == current_priority and incoming.get("value") != current.get("value"):
        conflicts.append(
            f"{field_name}: {current['source_name']} vs {incoming['source_name']}"
        )
    return current


class ResearchSnapshot(StrictModel):
    model_config = ConfigDict(extra="forbid")

    code: str
    name: str
    price: dict
    kline: list[dict]
    fundamentals: dict
    valuation: dict
    industry_macro: dict
    news_events: list[dict]
    portfolio: dict
    risk_profile: str
    sources: list[SourceStamp]
    data_conflicts: list[str]
    captured_at: datetime

    def evaluate_quality(self) -> QualityGate:
        return evaluate_quality(self)


def evaluate_quality(snapshot: ResearchSnapshot) -> QualityGate:
    missing_items: list[str] = []
    if _is_missing(snapshot.code) or _is_missing(snapshot.name):
        missing_items.append("stock_identity")
    if not _is_valid_latest_price(snapshot.price.get("price")) or not _is_valid_iso_date(
        snapshot.price.get("as_of")
    ):
        missing_items.append("latest_price")
    if len(snapshot.kline) < 120:
        missing_items.append("kline_120")
    if _is_missing(snapshot.fundamentals.get("as_of")):
        missing_items.append("fundamentals_as_of")

    conflicts = list(snapshot.data_conflicts)
    blocked_horizons: list[str] = []
    score = 100 - 25 * len(missing_items) - 20 * len(conflicts)
    passed = not missing_items and not conflicts
    if not passed:
        blocked_horizons = ["short", "medium", "long"]
    elif len(snapshot.fundamentals.get("periods", [])) < 8:
        blocked_horizons = ["long"]
        score -= 10

    return QualityGate(
        passed=passed,
        score=max(0, score),
        missing_items=missing_items,
        stale_items=[],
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
        try:
            connection = sqlite3.connect(str(self.db_path))
            row = connection.execute(
                "SELECT name FROM stock_list "
                "WHERE REPLACE(REPLACE(REPLACE(code, 'sh', ''), 'sz', ''), 'bj', '') = ? "
                "LIMIT 1",
                (clean_code,),
            ).fetchone()
            connection.close()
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

    async def build_snapshot(
        self,
        code: str,
        risk_profile: str = "balanced",
    ) -> ResearchSnapshot:
        identity, kline, fundamentals, portfolio_data = await asyncio.gather(
            asyncio.to_thread(self.load_identity, code),
            asyncio.to_thread(self.load_kline, code),
            asyncio.to_thread(self.load_fundamentals, code),
            asyncio.to_thread(self.load_portfolio, code),
        )
        captured_at = datetime.now().astimezone()
        captured_date = captured_at.date().isoformat()
        latest_kline = kline[-1] if kline else {}
        price_as_of = str(latest_kline.get("date") or "")
        fundamentals_as_of = str(fundamentals.get("as_of") or "")
        sources = [
            SourceStamp(
                name="local_database:stock_list",
                as_of=captured_date,
                fetched_at=captured_at,
                url="",
            ),
            SourceStamp(
                name="structured_market_data:kline",
                as_of=price_as_of,
                fetched_at=captured_at,
                url="",
            ),
            SourceStamp(
                name="company_report:fundamentals",
                as_of=fundamentals_as_of,
                fetched_at=captured_at,
                url="",
            ),
            SourceStamp(
                name="local_database:portfolio",
                as_of=captured_date,
                fetched_at=captured_at,
                url="",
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
            data_conflicts=[],
            captured_at=captured_at,
        )
