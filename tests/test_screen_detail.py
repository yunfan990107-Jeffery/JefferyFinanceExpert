from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from core.screen_detail import build_screen_detail


def make_frame(rows: int = 140) -> pd.DataFrame:
    close = np.linspace(20.0, 28.0, rows) + np.sin(np.arange(rows) / 5) * 0.8
    open_ = close - np.where(np.arange(rows) % 3 == 0, 0.35, -0.12)
    volume = 1_000_000 + (np.arange(rows) % 17) * 25_000
    return pd.DataFrame(
        {
            "date": pd.date_range("2026-01-01", periods=rows, freq="D"),
            "open": open_,
            "high": np.maximum(open_, close) + 0.5,
            "low": np.minimum(open_, close) - 0.5,
            "close": close,
            "volume": volume.astype(float),
            "pct_chg": pd.Series(close).pct_change().fillna(0).to_numpy() * 100,
            "turnover": np.full(rows, 1.25),
        }
    )


def test_build_screen_detail_exposes_real_signal_metrics():
    frame = make_frame()

    detail = build_screen_detail("600000", frame)

    assert detail["code"] == "600000"
    assert len(detail["dimensions"]) == 12
    assert detail["metrics"]["close"] == pytest.approx(frame.iloc[-1]["close"], abs=0.01)
    assert detail["metrics"]["white_line"] is not None
    assert detail["metrics"]["yellow_line"] is not None
    assert detail["metrics"]["low_60d"] == pytest.approx(frame.tail(60)["low"].min(), abs=0.01)
    assert 0 <= detail["quality_score"] <= 100
    assert detail["passed_dimensions"] == sum(item["passed"] for item in detail["dimensions"])
    assert detail["status"] in {"重点关注", "候选", "观察"}
    assert detail["summary"]
    assert {row["key"] for row in detail["signal_quality"]} >= {
        "trend",
        "quality_score",
        "b1_dimensions",
        "j",
        "macd",
        "brick",
    }


def test_build_screen_detail_rejects_insufficient_kline_history():
    with pytest.raises(ValueError, match="at least 120"):
        build_screen_detail("600000", make_frame(80))
