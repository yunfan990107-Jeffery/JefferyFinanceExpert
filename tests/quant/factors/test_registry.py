"""registry.py：注册、版本解析与面板计算。"""
from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from core.quant import factors
from core.quant.errors import ContractError
from core.quant.factors.base import FactorDefinition, FactorOutputColumn, FactorParam
from core.quant.factors.registry import (
    compute_factor,
    compute_factor_by_ref,
    register,
    registered_factors,
    resolve,
)
from tests.quant.factors.conftest import make_bars


def _stub_definition(name: str, version: str) -> FactorDefinition:
    def compute(bars: pd.DataFrame, params) -> pd.DataFrame:
        close = bars["continuous_close"].astype(float)
        return pd.DataFrame(
            {
                "value": close * float(params["mult"]),
                "flag": close > 0,
            },
            index=bars.index,
        )

    return FactorDefinition(
        name=name,
        version=version,
        description="stub",
        params=(FactorParam("mult", 2.0, "number"),),
        required_columns=("continuous_close",),
        min_lookback=0,
        output_columns=(
            FactorOutputColumn("value", "float", "never"),
            FactorOutputColumn("flag", "bool", "never"),
        ),
        compute=compute,
    )


class TestRegistration:
    def test_builtin_factors_registered_on_import(self):
        names = {d.name for d in registered_factors()}
        assert {
            "price.ma",
            "price.return",
            "volume.ma",
            "volume.ratio",
            "price.limit_up",
            "price.ma_cross",
            "zg.dual_line",
            "zg.kdj",
            "volume.turnover",
            "zg.b1",
            "zg.b2",
            "zg.brick",
            "price_volume.double_up_five",
        } <= names

    def test_duplicate_registration_rejected(self):
        definition = _stub_definition("test.dup", "1.0.0")
        register(definition)
        with pytest.raises(ContractError):
            register(_stub_definition("test.dup", "1.0.0"))


class TestResolve:
    def test_reversal_factor_versions_are_resolvable(self):
        assert resolve("zg.b1.v1").version == "1.0.0"
        assert resolve("zg.b1.v2").version == "2.0.0"
        assert resolve("zg.b1.v3").version == "3.0.1"
        assert resolve("zg.b1").version == "3.0.1"
        assert resolve("price_volume.double_up_five.v1").version == "1.0.0"
        assert resolve("price_volume.double_up_five.v2").version == "2.0.0"
        assert resolve("price_volume.double_up_five").version == "2.0.0"

    def test_exact_name_and_version(self):
        assert resolve("zg.b1", "1.0.0").name == "zg.b1"

    def test_latest_version_when_version_none(self):
        register(_stub_definition("test.latest", "1.0.0"))
        register(_stub_definition("test.latest", "1.1.0"))
        assert resolve("test.latest").version == "1.1.0"

    def test_combined_v_ref_resolves(self):
        # 策略 JSON 中的 "zg.b1.v1" 引用形式。
        definition = resolve("zg.b1.v1")
        assert definition.name == "zg.b1"
        assert definition.version.split(".")[0] == "1"

    def test_combined_v_ref_with_explicit_version(self):
        definition = resolve("zg.b1.v1", version="1.0.0")
        assert definition.name == "zg.b1"

    def test_unknown_factor_rejected(self):
        with pytest.raises(ContractError):
            resolve("no.such.factor")

    def test_unknown_version_rejected(self):
        with pytest.raises(ContractError):
            resolve("zg.b1", "9.9.9")


class TestComputeFactor:
    def test_panel_output_shape_and_index_columns(self):
        bars_a = make_bars([10.0, 11.0, 12.0], ts_code="600000.SH")
        bars_b = make_bars([20.0, 19.0, 21.0], ts_code="000001.SZ")
        panel = pd.concat([bars_b, bars_a], ignore_index=True)  # 故意乱序

        result = compute_factor(resolve("price.ma"), panel, {"period": 2})

        assert list(result.columns[:2]) == ["ts_code", "trade_date"]
        assert list(result.columns[2:]) == ["ma"]
        # 排序稳定：按 (ts_code, trade_date)。
        assert list(result["ts_code"]) == ["000001.SZ"] * 3 + ["600000.SH"] * 3
        ma_values = result["ma"].tolist()
        # period=2：每只股票首行无均线。
        assert pd.isna(ma_values[0]) and pd.isna(ma_values[3])
        assert ma_values[1] == pytest.approx((20.0 + 19.0) / 2)
        assert ma_values[2] == pytest.approx((19.0 + 21.0) / 2)
        assert ma_values[4] == pytest.approx((10.0 + 11.0) / 2)
        assert ma_values[5] == pytest.approx((11.0 + 12.0) / 2)

    def test_input_not_mutated(self):
        bars = make_bars(list(range(10, 20)))
        before = bars.copy(deep=True)
        compute_factor(resolve("zg.b1"), bars)
        pd.testing.assert_frame_equal(bars, before)

    def test_missing_required_column_rejected(self):
        bars = make_bars([10.0, 11.0]).drop(columns=["continuous_close"])
        with pytest.raises(ContractError):
            compute_factor(resolve("price.ma"), bars)

    def test_unknown_param_rejected(self):
        bars = make_bars([10.0, 11.0])
        with pytest.raises(ContractError):
            compute_factor(resolve("price.ma"), bars, {"bogus": 1})

    def test_compute_by_ref(self):
        bars = make_bars([10.0, 11.0, 12.0])
        result = compute_factor_by_ref("price.ma", bars, {"period": 3})
        assert result["ma"].isna().sum() == 2
        assert result["ma"].iloc[-1] == pytest.approx(11.0)
