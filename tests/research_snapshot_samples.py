from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from typing import Any


def make_snapshot(**overrides: Any):
    from core.research_snapshot import ResearchSnapshot
    from core.research_models import SourceStamp

    captured_at = datetime(2026, 8, 5, tzinfo=timezone.utc)
    trading_dates = []
    cursor = date(2026, 8, 4)
    while len(trading_dates) < 120:
        if cursor.weekday() < 5:
            trading_dates.append(cursor)
        cursor -= timedelta(days=1)
    trading_dates.reverse()
    kline = [
        {
            "date": trading_day.isoformat(),
            "open": 99.0,
            "high": 101.0,
            "low": 98.0,
            "close": 100.0,
            "volume": 1_000_000.0,
        }
        for trading_day in trading_dates
    ]
    report_dates = [
        "2026-06-30",
        "2026-03-31",
        "2025-12-31",
        "2025-09-30",
        "2025-06-30",
        "2025-03-31",
        "2024-12-31",
        "2024-09-30",
    ]
    periods = [
        {
            "period": report_date,
            "roe": 10.0,
            "net_margin": 20.0,
            "debt_ratio": 40.0,
            "revenue": 1_000_000_000.0,
            "net_profit": 200_000_000.0,
        }
        for report_date in report_dates
    ]
    sources = [
        SourceStamp(
            name="identity:structured_market_data:local_sqlite_stock_list",
            as_of="2026-08-04",
            fetched_at=captured_at,
        ),
        SourceStamp(
            name="kline:structured_market_data:daily_k",
            as_of="2026-08-04",
            fetched_at=captured_at,
        ),
        SourceStamp(
            name=(
                "fundamentals:structured_market_data:"
                "akshare_em_financial_analysis_and_balance_sheet"
            ),
            as_of="2026-06-30",
            fetched_at=captured_at,
        ),
        SourceStamp(
            name="portfolio:structured_market_data:local_state",
            as_of="2026-08-05",
            fetched_at=captured_at,
        ),
        SourceStamp(
            name="valuation:structured_market_data:sample_market_valuation",
            as_of="2026-08-04",
            fetched_at=captured_at,
        ),
        SourceStamp(
            name="industry_macro:structured_market_data:sample_industry_classification",
            as_of="2026-06-30",
            fetched_at=captured_at,
        ),
    ]
    values = {
        "code": "600000",
        "name": "示例股份",
        "price": {"price": 100.0, "as_of": "2026-08-04"},
        "kline": kline,
        "fundamentals": {"as_of": "2026-06-30", "periods": periods},
        "valuation": {"pe": 8.0, "pb": 0.9},
        "industry_macro": {"industry": "银行"},
        "news_events": [],
        "portfolio": {"position_pct": 15.0, "cost": 105.0},
        "risk_profile": "balanced",
        "sources": sources,
        "data_conflicts": [],
        "captured_at": captured_at,
    }
    values.update(overrides)
    return ResearchSnapshot(**values)
