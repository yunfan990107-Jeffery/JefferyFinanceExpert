from __future__ import annotations

import os
from datetime import date, timedelta

import pytest

from core.quant.data.tushare_provider import TushareProvider

pytestmark = pytest.mark.tushare_live

#: smoke 窗口：最近 5 个交易日，绝不超出（设计书 §14.3 / 计划 §7）。
WINDOW_DAYS = 5


@pytest.fixture(scope="module")
def provider():
    if not os.environ.get("TUSHARE_TOKEN"):
        pytest.skip("TUSHARE_TOKEN not set; live smoke test skipped")
    return TushareProvider(token=None)


def test_tushare_live_five_day_window(provider: TushareProvider) -> None:
    """真实 Tushare 小范围 smoke test：不写生产 DuckDB，输出不含 Token。"""
    end = date.today()
    calendar = provider.trade_calendar(end - timedelta(days=30), end)
    open_days = sorted(
        {day for day, is_open in zip(calendar["cal_date"], calendar["is_open"]) if int(is_open) == 1}
    )[- (WINDOW_DAYS + 1) :]
    assert len(open_days) >= WINDOW_DAYS

    basic = provider.stock_basic()
    assert not basic.empty
    assert "ts_code" in basic.columns
    assert "market" in basic.columns

    available: list[date] = []
    for day in open_days:
        daily = provider.daily(day)
        if daily.empty:
            # 最新交易日的数据可能尚未发布（Tushare 盘后更新）；
            # 缓冲窗口保证仍有至少 5 个交易日可用于验证。
            continue
        assert {"open", "high", "low", "close", "vol", "amount"} <= set(daily.columns)
        available.append(day)
    assert len(available) >= WINDOW_DAYS, (
        f"only {len(available)} days have published daily data"
    )

    latest = available[-1]
    adj = provider.adj_factor(latest)
    assert not adj.empty and "adj_factor" in adj.columns

    daily_basic = provider.daily_basic(latest)
    assert not daily_basic.empty
    assert "volume_ratio" in daily_basic.columns

    limits = provider.stock_limits(latest)
    assert not limits.empty
    assert {"up_limit", "down_limit"} <= set(limits.columns)

    index = provider.index_daily("000300.SH", open_days[0], latest)
    assert not index.empty
    assert "close" in index.columns
