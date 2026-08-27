"""Factor protocol primitives: definitions, param resolution, validation, signatures.

每个因子用 :class:`FactorDefinition` 声明身份（名称、语义版本、参数、依赖、
回看窗口、输出列与空值语义）。计算函数是纯函数：只接收单只股票的标准行情
DataFrame 和显式参数，不访问数据库、环境变量、系统时间或网络；相同输入、
参数和版本必须产生逐位一致的结果。
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from typing import Any, Callable, Mapping

import numpy as np
import pandas as pd

from core.quant.contracts import FACTOR_INDEX_COLUMNS
from core.quant.errors import ContractError

#: 输出列允许的 dtype 语义。
VALID_OUTPUT_DTYPES = ("float", "bool", "int")

#: 空值语义：never=不允许空值；warmup=仅允许在前 min_lookback 行；missing_input=输入缺失处可为空。
VALID_NULL_SEMANTICS = ("never", "warmup", "missing_input")


@dataclass(frozen=True)
class FactorParam:
    """一个可配置参数及其默认值。"""

    name: str
    default: Any
    kind: str = "number"  # number | int | bool | int_list
    description: str = ""


@dataclass(frozen=True)
class FactorOutputColumn:
    """一列输出的 dtype 与空值语义。"""

    name: str
    dtype: str  # VALID_OUTPUT_DTYPES
    null_semantics: str  # VALID_NULL_SEMANTICS


#: 计算函数签名：单只股票标准行情 DataFrame（按 trade_date 升序）+ 显式参数。
FactorCompute = Callable[[pd.DataFrame, Mapping[str, Any]], pd.DataFrame]


@dataclass(frozen=True)
class FactorDefinition:
    """不可变的因子声明。compute 只做确定性计算。"""

    name: str
    version: str
    description: str
    params: tuple[FactorParam, ...]
    required_columns: tuple[str, ...]
    min_lookback: int
    output_columns: tuple[FactorOutputColumn, ...]
    compute: FactorCompute

    def __post_init__(self) -> None:
        if not self.name or not isinstance(self.name, str):
            raise ContractError("factor name must be a non-empty string")
        _validate_version(self.version)
        if self.min_lookback < 0:
            raise ContractError("min_lookback must be >= 0")
        names = [c.name for c in self.output_columns]
        if len(names) != len(set(names)):
            raise ContractError(f"factor {self.name} has duplicate output columns")
        for column in self.output_columns:
            if column.dtype not in VALID_OUTPUT_DTYPES:
                raise ContractError(f"invalid dtype {column.dtype!r} for {self.name}.{column.name}")
            if column.null_semantics not in VALID_NULL_SEMANTICS:
                raise ContractError(
                    f"invalid null semantics {column.null_semantics!r} for {self.name}.{column.name}"
                )
        param_names = [p.name for p in self.params]
        if len(param_names) != len(set(param_names)):
            raise ContractError(f"factor {self.name} has duplicate params")
        if FACTOR_INDEX_COLUMNS[0] in names or FACTOR_INDEX_COLUMNS[1] in names:
            raise ContractError("output columns must not shadow index columns")


def _validate_version(version: str) -> None:
    parts = version.split(".")
    if len(parts) != 3 or not all(part.isdigit() for part in parts):
        raise ContractError(f"factor version must be semver, got {version!r}")


def resolve_params(
    definition: FactorDefinition, params: Mapping[str, Any] | None
) -> dict[str, Any]:
    """合并默认参数；未知参数或类型不符立即失败。"""
    resolved: dict[str, Any] = {p.name: p.default for p in definition.params}
    provided = dict(params or {})
    known = {p.name for p in definition.params}
    for key, value in provided.items():
        if key not in known:
            raise ContractError(
                f"unknown param {key!r} for factor {definition.name} v{definition.version}"
            )
        resolved[key] = _coerce_param(definition, key, value)
    return resolved


def _coerce_param(definition: FactorDefinition, key: str, value: Any) -> Any:
    kind = next(p.kind for p in definition.params if p.name == key)
    if kind == "number":
        if isinstance(value, bool) or not isinstance(value, (int, float, np.floating, np.integer)):
            raise ContractError(f"param {key!r} of {definition.name} must be a number")
        return float(value)
    if kind == "int":
        if isinstance(value, bool) or not isinstance(value, (int, np.integer)):
            raise ContractError(f"param {key!r} of {definition.name} must be an int")
        return int(value)
    if kind == "bool":
        if not isinstance(value, (bool, np.bool_)):
            raise ContractError(f"param {key!r} of {definition.name} must be a bool")
        return bool(value)
    if kind == "int_list":
        if not isinstance(value, (list, tuple)) or not all(
            isinstance(v, int) and not isinstance(v, bool) for v in value
        ):
            raise ContractError(f"param {key!r} of {definition.name} must be a list of ints")
        return [int(v) for v in value]
    raise ContractError(f"unsupported param kind {kind!r}")


def canonical_params(
    definition: FactorDefinition, params: Mapping[str, Any] | None
) -> str:
    """规范化参数 JSON：键排序、数值统一，用于签名与缓存身份。"""
    resolved = resolve_params(definition, params)
    return json.dumps(resolved, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def factor_signature(
    definition: FactorDefinition,
    params: Mapping[str, Any] | None,
    input_data_version: str,
) -> str:
    """因子签名 = name + version + canonical_params + input_data_version 的 SHA-256。"""
    payload = json.dumps(
        {
            "name": definition.name,
            "version": definition.version,
            "params": json.loads(canonical_params(definition, params)),
            "input_data_version": input_data_version,
        },
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _check_dtype(column_name: str, dtype_semantic: str, series: pd.Series) -> None:
    if dtype_semantic == "float":
        if not pd.api.types.is_float_dtype(series):
            raise ContractError(f"column {column_name!r} must be float, got {series.dtype}")
        return
    if dtype_semantic == "bool":
        if not (pd.api.types.is_bool_dtype(series)):
            raise ContractError(f"column {column_name!r} must be bool, got {series.dtype}")
        return
    # int
    if not pd.api.types.is_integer_dtype(series):
        raise ContractError(f"column {column_name!r} must be integer, got {series.dtype}")


def validate_factor_result(
    definition: FactorDefinition,
    bars: pd.DataFrame,
    result: pd.DataFrame,
) -> None:
    """通用结果校验：索引一致、列集合精确、dtype 正确、空值符合语义。"""
    if not result.index.equals(bars.index):
        raise ContractError(f"factor {definition.name} result index does not match input bars")

    expected = [c.name for c in definition.output_columns]
    if list(result.columns) != expected:
        raise ContractError(
            f"factor {definition.name} result columns {list(result.columns)} != declared {expected}"
        )

    for column in definition.output_columns:
        series = result[column.name]
        _check_dtype(f"{definition.name}.{column.name}", column.dtype, series)
        nulls = series.isna()
        if not nulls.any():
            continue
        if column.null_semantics == "never":
            raise ContractError(f"column {definition.name}.{column.name} must never be null")
        if column.null_semantics == "warmup":
            illegal = nulls.copy()
            illegal.iloc[: definition.min_lookback] = False
            if illegal.any():
                first_bad = int(illegal.to_numpy().nonzero()[0][0])
                raise ContractError(
                    f"column {definition.name}.{column.name} has null past warmup "
                    f"(row {first_bad} >= lookback {definition.min_lookback})"
                )


def ensure_required_columns(definition: FactorDefinition, bars: pd.DataFrame) -> None:
    missing = [c for c in definition.required_columns if c not in bars.columns]
    if missing:
        raise ContractError(
            f"factor {definition.name} v{definition.version} missing input columns: {missing}"
        )
