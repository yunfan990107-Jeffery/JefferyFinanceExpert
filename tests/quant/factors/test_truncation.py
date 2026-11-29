"""防前视专项：截断不变性。

同一行情截断到 t 日后，t 日因子值必须与完整数据集一致
（等价于“修改 t+1 之后的数据不能改变 t 日信号”）。
"""
from __future__ import annotations

import pandas as pd
import pytest

from core.quant.factors import compute_factor_by_ref, resolve
from tests.quant.factors.conftest import random_walk_bars

FACTOR_REFS = [
    "price.ma",
    "price.return",
    "volume.ma",
    "volume.ratio",
    "price.limit_up",
    "price.ma_cross",
    "zg.dual_line",
    "zg.kdj",
    "zg.b1.v1",
    "zg.b1.v2",
    "zg.b1.v3",
    "zg.b2.v1",
    "zg.brick.v1",
    "price_volume.double_up_five.v1",
    "price_volume.double_up_five.v2",
]

PARAMS = {
    "price.ma": {"period": 5},
    "price.return": {"n": 5},
    "volume.ma": {"period": 5},
    "volume.ratio": {"period": 5},
    "price.limit_up": {"n": 10},
    "price.ma_cross": {"period": 5},
}


@pytest.mark.parametrize("ref", FACTOR_REFS)
def test_truncation_invariance(ref):
    bars = random_walk_bars(42, 260)
    full = compute_factor_by_ref(ref, bars, PARAMS.get(ref))
    truncated = compute_factor_by_ref(ref, bars.iloc[:-20].reset_index(drop=True), PARAMS.get(ref))

    kept = full.iloc[: len(full) - 20].reset_index(drop=True)
    pd.testing.assert_frame_equal(
        kept,
        truncated,
        check_dtype=False,
    )


def test_panel_truncation_by_date():
    """面板按日期截断同样保持不变性。"""
    bars_a = random_walk_bars(1, 200, ts_code="600000.SH")
    bars_b = random_walk_bars(2, 200, ts_code="000001.SZ")
    panel = pd.concat([bars_a, bars_b], ignore_index=True)

    full = compute_factor_by_ref("zg.b1.v3", panel)
    cut_date = panel["trade_date"].max()
    truncated = compute_factor_by_ref(
        "zg.b1.v3", panel[panel["trade_date"] < cut_date]
    )

    kept = full[full["trade_date"] < cut_date].reset_index(drop=True)
    pd.testing.assert_frame_equal(kept, truncated, check_dtype=False)


def test_repeated_runs_bit_identical():
    bars = random_walk_bars(7, 200)
    first = compute_factor_by_ref("zg.brick", bars)
    second = compute_factor_by_ref("zg.brick", bars)
    pd.testing.assert_frame_equal(first, second)


def test_all_builtin_factors_have_min_lookback_declared():
    for definition in [resolve(ref) for ref in FACTOR_REFS]:
        assert definition.min_lookback >= 0
        assert definition.output_columns
