from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from typing import Any


def make_snapshot(**overrides: Any):
    from core.research_snapshot import ResearchSnapshot

    start = date(2026, 2, 16)
    kline = [
        {
            "date": (start + timedelta(days=offset)).isoformat(),
            "open": 99.0,
            "high": 101.0,
            "low": 98.0,
            "close": 100.0,
            "volume": 1_000_000.0,
        }
        for offset in range(120)
    ]
    periods = [
        {
            "period": f"202{4 - offset // 4}-{12 - (offset % 4) * 3:02d}-31",
            "roe": 10.0,
            "net_margin": 20.0,
            "debt_ratio": 40.0,
            "revenue": 1_000_000_000.0,
            "net_profit": 200_000_000.0,
        }
        for offset in range(8)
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
        "sources": [],
        "data_conflicts": [],
        "captured_at": datetime.now(timezone.utc),
    }
    values.update(overrides)
    return ResearchSnapshot(**values)
