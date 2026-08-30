"""zg_b1.py：B1 v1 子项、兼容命中与已知答案。"""
from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from core.quant.factors import compute_factor_by_ref, resolve
from tests.quant.factors.conftest import make_bars, random_walk_bars


def _compute(bars, params=None):
    return compute_factor_by_ref("zg.b1.v1", bars, params)


class TestSubItems:
    def test_all_columns_present(self):
        definition = resolve("zg.b1.v1")
        bars = make_bars([10.0] * 20)
        result = _compute(bars)
        assert list(result.columns[2:]) == [c.name for c in definition.output_columns]

    def test_close_not_below_previous_close_semantics(self):
        bars = make_bars([10.0, 10.0, 9.9, 10.1])
        result = _compute(bars)
        # 相等也算“不低于前收”；首日无前收为 NA。
        assert pd.isna(result["close_not_below_previous_close"].iloc[0])
        assert bool(result["close_not_below_previous_close"].iloc[1])
        assert not bool(result["close_not_below_previous_close"].iloc[2])
        assert bool(result["close_not_below_previous_close"].iloc[3])

    def test_volume_spike_window(self):
        # 30 日均量约 100；第 30 天（索引 29）放量 3 倍 → 当日与之后 4 日内 spike 为真。
        closes = [10.0] * 40
        volumes = [100.0] * 29 + [300.0] + [100.0] * 10
        bars = make_bars(closes, volumes)
        result = _compute(bars)
        assert bool(result["volume_spike_2_4x"].iloc[29])
        assert bool(result["volume_spike_2_4x"].iloc[33])
        assert not bool(result["volume_spike_2_4x"].iloc[34])
        # max ratio 列记录窗口内最大量比；avg30 含放量日 → 当日量比 300/(3200/30)=2.8125。
        assert result["max_volume_ratio_30d_in_5d"].iloc[33] == pytest.approx(
            300.0 / (29 * 100.0 + 300.0) * 30.0, rel=1e-6
        )
        assert result["max_volume_ratio_30d_in_5d"].iloc[34] < 1.1

    def test_j_threshold_param(self):
        bars = make_bars([10.0] * 50)
        default = _compute(bars)
        relaxed = _compute(bars, {"j_threshold": 90.0})
        # 放宽阈值后 j_below 应更宽松。
        if not bool(default["j_below_16"].iloc[-1]):
            assert bool(relaxed["j_below_16"].iloc[-1])

    def test_passed_count_and_compat_boundary(self):
        # 构造一个恰好 4 项通过的序列：让“收盘不低于前收”这一项失败。
        rng = np.random.default_rng(5)
        found = None
        for _ in range(200):
            closes = 10.0 * np.cumprod(1.0 + rng.normal(0.0, 0.03, 160))
            volumes = rng.lognormal(11.5, 0.5, 160)
            spike_at = len(closes) - 2
            volumes[spike_at] = volumes[:spike_at].mean() * 3.0
            closes[-1] = closes[-2] * 0.99  # 收盘低于前收
            bars = make_bars(closes, volumes)
            result = _compute(bars)
            row = result.iloc[-1]
            if (
                bool(row["white_above_yellow"])
                and bool(row["close_above_yellow"])
                and bool(row["volume_spike_2_4x"])
                and not bool(row["close_not_below_previous_close"])
            ):
                found = (result, row)
                break
        assert found is not None, "200 次尝试内未构造出 4/5 样本"
        _result, row = found
        # 前 4 项通过 + 最后一项失败 = 4/5 兼容命中。
        assert int(row["passed_count"]) == 4
        assert bool(row["compat_hit_4_of_5"])

    def test_strict_hit_requires_exactly_the_four_confirmed_items(self):
        bars = random_walk_bars(52, 240)
        result = _compute(bars)
        expected = (
            result["white_above_yellow"].fillna(False)
            & result["j_below_16"].fillna(False)
            & result["close_above_yellow"].fillna(False)
            & result["volume_spike_2_4x"].fillna(False)
        )
        pd.testing.assert_series_equal(
            result["strict_hit_4_of_4"].astype(bool),
            expected.astype(bool),
            check_names=False,
        )

    def test_strict_hit_does_not_depend_on_previous_close_item(self):
        bars = random_walk_bars(73, 240)
        result = _compute(bars)
        strict_expected = (
            result["white_above_yellow"].fillna(False)
            & result["j_below_16"].fillna(False)
            & result["close_above_yellow"].fillna(False)
            & result["volume_spike_2_4x"].fillna(False)
        )
        assert (
            result.loc[
                result["close_not_below_previous_close"].eq(False),
                "strict_hit_4_of_4",
            ].astype(bool)
            == strict_expected.loc[
                result["close_not_below_previous_close"].eq(False)
            ].astype(bool)
        ).all()

    def test_score_in_range(self):
        bars = random_walk_bars(21, 200)
        score = _compute(bars)["score_0_100"]
        finite = score.dropna()
        assert ((finite >= 0.0) & (finite <= 100.0)).all()
