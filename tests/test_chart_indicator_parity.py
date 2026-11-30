import json
from math import isnan
from pathlib import Path

import pandas as pd
import pytest

from core.tools import calc_indicators
from core.zg_indicators import calc_kdj, calc_macd


def test_browser_fixture_checks_same_samples_as_research_indicators_and_ai_tool():
    fixture = Path(__file__).resolve().parents[1] / "web/src/__tests__/fixtures/indicator-parity.json"
    reference = json.loads(fixture.read_text(encoding="utf-8"))
    closes = [10 + i * i % 17 + i / 4 for i in range(reference["sampleCount"])]
    bars = [{"close": close, "high": close + 5, "low": close - 1} for close in closes]

    for sample, checks in [(bars, reference["sampleChecks"]), (reference["gapSample"], reference["gapChecks"])]:
        frame = pd.DataFrame(sample)
        macd = calc_macd(frame.close)
        kdj = calc_kdj(frame.high, frame.low, frame.close)
        for index, *expected in checks:
            actual = [*macd.iloc[index], *kdj.iloc[index]]
            for value, baseline in zip(actual, expected):
                if baseline is None:
                    assert isnan(value)
                else:
                    assert value == pytest.approx(baseline, abs=1e-8, rel=0)

    ai = calc_indicators(bars)
    keys = ["macd_dif", "macd_dea", "macd_bar", "kdj_k", "kdj_d", "kdj_j"]
    assert [ai[key] for key in keys] == pytest.approx(reference["sampleChecks"][-1][1:], abs=1e-8, rel=0)
