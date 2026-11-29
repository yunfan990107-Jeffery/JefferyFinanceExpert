from datetime import date
import importlib

import pandas as pd
import pytest


def module():
    try:
        return importlib.import_module("core.strategy_two.matching")
    except ModuleNotFoundError:
        pytest.fail("label-free matching is not implemented")


def sample():
    return pd.DataFrame(dict(
        ts_code=[f"60000{i}.SH" for i in range(8)], trade_date=[date(2024, 1, 2)] * 8,
        research_eligible=[True] * 8, entry_basic=[True, False, False, False, False, False, False, False],
        trend20=[0.11, 0.12, 0.13, 0.14, -0.1, -0.2, -0.3, -0.4],
        vol20=[0.11, 0.12, 0.13, 0.14, 0.9, 0.8, 0.7, 0.6],
        liquidity20=[10.1, 10.2, 10.3, 10.4, 1, 2, 3, 4],
    ))


def test_matches_only_eligible_non_signals_and_does_not_read_labels():
    bars = sample()
    bars.loc[4, "research_eligible"] = False
    first = module().match_day(bars, "entry_basic", caliper=1.0)
    bars["future_profit"] = [100, 200, 300, -1000, 999, 888, 777, 555]
    second = module().match_day(bars, "entry_basic", caliper=1.0)
    pd.testing.assert_frame_equal(first, second)
    assert first.iloc[0].matched
    selected = {first.iloc[0][f"control_{i}"] for i in range(3)}
    assert len(selected) == 3
    assert not selected & {"600000.SH", "600004.SH"}


def test_unmatched_target_is_retained_and_not_replaced_by_future_survivors():
    result = module().match_day(sample(), "entry_basic", caliper=0.01)
    assert len(result) == 1
    assert not result.iloc[0].matched
    assert pd.isna(result.iloc[0].control_0)


def test_single_date_duplicate_or_missing_features_are_rejected():
    bars = sample()
    bars.loc[1, "trade_date"] = date(2024, 1, 3)
    with pytest.raises(ValueError, match="one date"):
        module().match_day(bars, "entry_basic")
    bars = sample()
    with pytest.raises(ValueError, match="duplicate"):
        module().match_day(pd.concat([bars, bars.iloc[[0]]]), "entry_basic")
