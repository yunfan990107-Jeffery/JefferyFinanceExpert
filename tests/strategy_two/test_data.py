"""Strategy-two inputs are built from raw historical membership, never labels."""
from datetime import date
import importlib

import numpy as np
import pandas as pd
import pytest

from tests.quant.factors.conftest import make_bars, random_walk_bars


def module():
    try:
        return importlib.import_module("core.strategy_two.data")
    except ModuleNotFoundError:
        pytest.fail("strategy-two label-free data builder is not implemented")


def test_mainboard_history_pool_keeps_delisted_and_current_st():
    master = pd.DataFrame([
        dict(ts_code="600000.SH", market="主板", exchange="SSE", list_status="D", is_current_st=True),
        dict(ts_code="000001.SZ", market="主板", exchange="SZSE", list_status="L", is_current_st=False),
        dict(ts_code="300001.SZ", market="创业板", exchange="SZSE", list_status="L", is_current_st=False),
        dict(ts_code="688001.SH", market="主板", exchange="SSE", list_status="L", is_current_st=False),
    ])
    assert module().historical_codes(master) == ["000001.SZ", "600000.SH"]


def test_features_require_114_actual_rows_and_never_export_labels():
    bars = random_walk_bars(2, 300)
    bars["future_profit"] = 1000  # Must not get projected into the new input.
    result = module().build_features(bars)
    assert not result.research_eligible.iloc[:113].any()
    assert result.research_eligible.iloc[113:].all()
    assert "future_profit" not in result
    assert {"entry_naked", "entry_basic", "entry_strong", "trend20", "vol20", "liquidity20"} <= set(result)
    assert not result.loc[:112, ["entry_naked", "entry_basic", "entry_strong"]].any().any()


def test_features_are_prefix_invariant():
    bars = random_walk_bars(42, 300)
    full = module().build_features(bars)
    prefix = module().build_features(bars.iloc[:240])
    pd.testing.assert_frame_equal(full.iloc[:240].reset_index(drop=True), prefix)


def test_features_do_not_make_history_outside_pool_eligible():
    bars = make_bars([10.0] * 130)
    bars["is_entry_eligible"] = False
    result = module().build_features(bars)
    assert not result.research_eligible.any()


def test_features_reject_duplicate_keys_and_invalid_adjusted_input():
    bars = random_walk_bars(42, 130)
    with pytest.raises(ValueError, match="duplicate"):
        module().build_features(pd.concat([bars, bars.iloc[[0]]], ignore_index=True))
    bars.loc[100, "continuous_close"] = np.nan
    with pytest.raises(ValueError, match="continuous"):
        module().build_features(bars)


def test_build_features_requires_one_stock():
    a = random_walk_bars(1, 130)
    b = random_walk_bars(2, 130, ts_code="000001.SZ")
    with pytest.raises(ValueError, match="one stock"):
        module().build_features(pd.concat([a, b], ignore_index=True))
