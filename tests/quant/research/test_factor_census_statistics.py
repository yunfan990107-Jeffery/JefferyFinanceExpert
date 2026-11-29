from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from core.quant.research.factor_census_statistics import (
    benjamini_hochberg,
    daily_quantile_spread,
    daily_rank_ic,
    freeze_direction,
    leave_one_out_excess,
)


def test_leave_one_out_excess_never_uses_the_row_as_its_own_control() -> None:
    frame = pd.DataFrame(
        {
            "trade_date": pd.to_datetime(["2026-01-05"] * 4),
            "industry": ["A", "A", "A", "B"],
            "slot_return": [1.0, 3.0, 5.0, 9.0],
        }
    )

    result = leave_one_out_excess(
        frame,
        outcome="slot_return",
        groups=["trade_date", "industry"],
    )

    assert result.iloc[:3].tolist() == pytest.approx([-3.0, 0.0, 3.0])
    assert np.isnan(result.iloc[3])


def test_benjamini_hochberg_is_monotone_in_original_order() -> None:
    adjusted = benjamini_hochberg([0.01, 0.04, 0.20, np.nan])

    assert adjusted[:3].tolist() == pytest.approx([0.03, 0.06, 0.20])
    assert np.isnan(adjusted[3])


def test_daily_rank_ic_uses_each_date_as_one_observation() -> None:
    frame = pd.DataFrame(
        {
            "trade_date": pd.to_datetime(["2026-01-05"] * 4 + ["2026-01-06"] * 4),
            "factor": [1, 2, 3, 4, 1, 2, 3, 4],
            "target": [2, 4, 6, 8, 8, 6, 4, 2],
        }
    )

    result = daily_rank_ic(frame, factor="factor", target="target")

    assert result.tolist() == pytest.approx([1.0, -1.0])
    assert list(result.index) == list(pd.to_datetime(["2026-01-05", "2026-01-06"]))


def test_quantile_spread_ranks_within_date_and_industry() -> None:
    rows = []
    for industry, offset in (("A", 0.0), ("B", 100.0)):
        for value in range(1, 11):
            rows.append(
                {
                    "trade_date": pd.Timestamp("2026-01-05"),
                    "industry": industry,
                    "factor": float(value),
                    "target": offset + float(value),
                }
            )
    frame = pd.DataFrame(rows)

    result = daily_quantile_spread(
        frame,
        factor="factor",
        target="target",
        neutral_groups=["industry"],
        quantiles=5,
    )

    assert result.iloc[0] == pytest.approx(8.0)


def test_freeze_direction_rejects_zero_or_missing_discovery_effect() -> None:
    assert freeze_direction(0.5) == 1
    assert freeze_direction(-0.5) == -1
    with pytest.raises(ValueError, match="non-zero"):
        freeze_direction(0.0)
    with pytest.raises(ValueError, match="finite"):
        freeze_direction(np.nan)

