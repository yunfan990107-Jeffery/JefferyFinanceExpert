"""因子注册中心：注册、版本解析与面板计算入口。"""
from __future__ import annotations

import re
from typing import Any, Mapping

import pandas as pd

from core.quant.contracts import FACTOR_INDEX_COLUMNS
from core.quant.errors import ContractError
from core.quant.factors.base import (
    FactorDefinition,
    ensure_required_columns,
    resolve_params,
    validate_factor_result,
)

_REGISTRY: dict[tuple[str, str], FactorDefinition] = {}

_VERSION_REF = re.compile(r"^(?P<name>.+)\.v(?P<major>\d+)$")


def register(definition: FactorDefinition) -> FactorDefinition:
    """注册因子；同名同版本重复注册直接失败，防止静默覆盖。"""
    key = (definition.name, definition.version)
    if key in _REGISTRY:
        raise ContractError(f"factor {definition.name} v{definition.version} already registered")
    _REGISTRY[key] = definition
    return definition


def _latest_version(name: str) -> FactorDefinition:
    candidates = [d for (n, _), d in _REGISTRY.items() if n == name]
    if not candidates:
        raise ContractError(f"unknown factor {name!r}")
    return max(candidates, key=lambda d: tuple(int(p) for p in d.version.split(".")))


def resolve(name: str, version: str | None = None) -> FactorDefinition:
    """按名称和版本解析因子。

    - 精确 ``name + version`` 优先。
    - ``name`` 形如 ``zg.b1.v1`` 时，剥离 ``.vN`` 并匹配主版本号。
    - ``version`` 为空时取该名称最新语义版本。
    """
    if version is not None:
        key = (name, version)
        if key in _REGISTRY:
            return _REGISTRY[key]

    match = _VERSION_REF.match(name)
    if match is not None:
        base_name = match.group("name")
        major = match.group("major")
        if version is not None:
            key = (base_name, version)
            if key in _REGISTRY and key[1].split(".")[0] == major:
                return _REGISTRY[key]
            raise ContractError(
                f"unknown factor {name!r} with explicit version {version!r}"
            )
        candidates = [
            d
            for (n, v), d in _REGISTRY.items()
            if n == base_name and v.split(".")[0] == major
        ]
        if candidates:
            return max(candidates, key=lambda d: tuple(int(p) for p in d.version.split(".")))
        raise ContractError(f"unknown factor {name!r}")

    if version is None:
        return _latest_version(name)
    raise ContractError(f"unknown factor {name!r} v{version!r}")


def registered_factors() -> list[FactorDefinition]:
    """返回已注册因子（用于诊断与测试）。"""
    return sorted(_REGISTRY.values(), key=lambda d: (d.name, d.version))


def compute_factor(
    definition: FactorDefinition,
    bars: pd.DataFrame,
    params: Mapping[str, Any] | None = None,
) -> pd.DataFrame:
    """对面板行情逐股计算因子，返回带 ``ts_code``/``trade_date`` 的结果。

    - 输入按 ``(ts_code, trade_date)`` 稳定排序；不修改调用方 DataFrame。
    - 每股独立计算并逐股校验，最后拼成统一结果。
    """
    ensure_required_columns(definition, bars)
    resolved = resolve_params(definition, params)

    ordered = bars.sort_values(
        list(FACTOR_INDEX_COLUMNS), kind="stable"
    ).reset_index(drop=True)

    pieces: list[pd.DataFrame] = []
    for _, group in ordered.groupby(FACTOR_INDEX_COLUMNS[0], sort=False):
        group = group.reset_index(drop=True)
        piece = definition.compute(group, resolved)
        validate_factor_result(definition, group, piece)
        combined = pd.concat(
            [group.loc[:, list(FACTOR_INDEX_COLUMNS)], piece], axis=1
        )
        pieces.append(combined)

    result = pd.concat(pieces, ignore_index=True)
    return result.sort_values(list(FACTOR_INDEX_COLUMNS), kind="stable").reset_index(drop=True)


def compute_factor_by_ref(
    name: str,
    bars: pd.DataFrame,
    params: Mapping[str, Any] | None = None,
    version: str | None = None,
) -> pd.DataFrame:
    """按名称引用计算因子（策略层入口）。"""
    return compute_factor(resolve(name, version), bars, params)
