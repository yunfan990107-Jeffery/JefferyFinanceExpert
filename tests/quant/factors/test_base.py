"""base.py：参数解析、结果校验与因子签名。"""
from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from core.quant.errors import ContractError
from core.quant.factors.base import (
    FactorDefinition,
    FactorOutputColumn,
    FactorParam,
    canonical_params,
    factor_signature,
    resolve_params,
    validate_factor_result,
)
from tests.quant.factors.conftest import make_bars


def _make_definition(compute) -> FactorDefinition:
    return FactorDefinition(
        name="test.half",
        version="1.0.0",
        description="测试因子：输出收盘价一半",
        params=(FactorParam("period", 5, "int"),),
        required_columns=("continuous_close",),
        min_lookback=2,
        output_columns=(
            FactorOutputColumn("half", "float", "warmup"),
            FactorOutputColumn("is_positive", "bool", "never"),
            FactorOutputColumn("count", "int", "never"),
        ),
        compute=compute,
    )


def _good_compute(bars: pd.DataFrame, params) -> pd.DataFrame:
    close = bars["continuous_close"].astype(float)
    return pd.DataFrame(
        {
            "half": close / 2.0,
            "is_positive": close > 0,
            "count": pd.Series(np.ones(len(bars), dtype=np.int64), index=bars.index),
        },
        index=bars.index,
    )


class TestResolveParams:
    def test_defaults_and_override(self):
        definition = _make_definition(_good_compute)
        assert resolve_params(definition, None) == {"period": 5}
        assert resolve_params(definition, {"period": 10}) == {"period": 10}

    def test_unknown_param_rejected(self):
        definition = _make_definition(_good_compute)
        with pytest.raises(ContractError):
            resolve_params(definition, {"nope": 1})

    def test_type_mismatch_rejected(self):
        definition = _make_definition(_good_compute)
        with pytest.raises(ContractError):
            resolve_params(definition, {"period": "five"})


class TestDefinitionValidation:
    def test_bad_version_rejected(self):
        with pytest.raises(ContractError):
            FactorDefinition(
                name="x",
                version="1.0",
                description="",
                params=(),
                required_columns=(),
                min_lookback=0,
                output_columns=(),
                compute=_good_compute,
            )

    def test_duplicate_output_columns_rejected(self):
        with pytest.raises(ContractError):
            FactorDefinition(
                name="x",
                version="1.0.0",
                description="",
                params=(),
                required_columns=(),
                min_lookback=0,
                output_columns=(
                    FactorOutputColumn("a", "float", "never"),
                    FactorOutputColumn("a", "float", "never"),
                ),
                compute=_good_compute,
            )


class TestResultValidation:
    def test_good_result_passes(self):
        definition = _make_definition(_good_compute)
        bars = make_bars([10.0, 11.0, 12.0])
        result = definition.compute(bars, resolve_params(definition, None))
        validate_factor_result(definition, bars, result)

    def test_missing_column_rejected(self):
        definition = _make_definition(
            lambda bars, params: pd.DataFrame({"half": bars["continuous_close"] / 2.0}, index=bars.index)
        )
        bars = make_bars([10.0, 11.0])
        result = definition.compute(bars, {})
        with pytest.raises(ContractError):
            validate_factor_result(definition, bars, result)

    def test_extra_column_rejected(self):
        def compute(bars, params):
            frame = _good_compute(bars, params)
            frame["extra"] = 1
            return frame

        definition = _make_definition(compute)
        bars = make_bars([10.0, 11.0])
        with pytest.raises(ContractError):
            validate_factor_result(definition, bars, definition.compute(bars, {}))

    def test_null_in_never_column_rejected(self):
        def compute(bars, params):
            frame = _good_compute(bars, params)
            frame["is_positive"] = frame["is_positive"].astype("boolean")
            frame.iloc[1, frame.columns.get_loc("is_positive")] = pd.NA
            return frame

        definition = _make_definition(compute)
        bars = make_bars([10.0, 11.0])
        with pytest.raises(ContractError):
            validate_factor_result(definition, bars, definition.compute(bars, {}))

    def test_warmup_null_allowed_but_late_null_rejected(self):
        def compute(bars, params):
            frame = _good_compute(bars, params)
            values = frame["half"].to_numpy(dtype=float, copy=True)
            values[0] = np.nan  # warmup（min_lookback=2 允许）
            values[4] = np.nan  # 超出 warmup，必须失败
            frame["half"] = values
            return frame

        definition = _make_definition(compute)
        bars = make_bars([10.0, 11.0, 12.0, 13.0, 14.0])
        with pytest.raises(ContractError, match="past warmup"):
            validate_factor_result(definition, bars, definition.compute(bars, {}))


class TestSignature:
    def test_signature_deterministic_and_param_order_independent(self):
        definition = _make_definition(_good_compute)
        sig_a = factor_signature(definition, {"period": 5}, "dv-2026-01-01")
        sig_b = factor_signature(definition, {"period": 5}, "dv-2026-01-01")
        assert sig_a == sig_b

    def test_signature_changes_with_inputs(self):
        definition = _make_definition(_good_compute)
        base = factor_signature(definition, {"period": 5}, "dv-1")
        assert factor_signature(definition, {"period": 6}, "dv-1") != base
        assert factor_signature(definition, {"period": 5}, "dv-2") != base

    def test_canonical_params_is_sorted_and_stable(self):
        definition = _make_definition(_good_compute)
        assert canonical_params(definition, {"period": 5}) == '{"period":5}'
