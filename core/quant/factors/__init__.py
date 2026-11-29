"""版本化因子注册中心入口。

导入本包即完成内置因子注册（幂等：仅首次导入生效）。
"""
from __future__ import annotations

from core.quant.factors.base import (
    FactorDefinition,
    FactorOutputColumn,
    FactorParam,
    canonical_params,
    factor_signature,
    resolve_params,
    validate_factor_result,
)
from core.quant.factors.registry import (
    compute_factor,
    compute_factor_by_ref,
    register,
    registered_factors,
    resolve,
)

# 导入触发注册。
from core.quant.factors import (  # noqa: E402,F401
    common,
    double_up_five,
    double_up_five_v2,
    zg_b1,
    zg_b1_v2,
    zg_b1_v3,
    zg_b2,
    zg_brick,
)

__all__ = [
    "FactorDefinition",
    "FactorOutputColumn",
    "FactorParam",
    "canonical_params",
    "factor_signature",
    "resolve_params",
    "validate_factor_result",
    "compute_factor",
    "compute_factor_by_ref",
    "register",
    "registered_factors",
    "resolve",
]
