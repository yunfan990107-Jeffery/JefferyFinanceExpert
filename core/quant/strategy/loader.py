"""策略 JSON 加载、校验、规范化与哈希。

- 相同的策略文件内容（键序无关）必须得到相同的规范化 JSON 与 SHA-256 哈希。
- 引用未知因子、未知字段或未注册输出列在加载阶段失败，不启动回测。
- 运行身份 = 策略哈希 + 数据版本 + 引擎版本 + 随机种子 的 SHA-256，
  相同输入必须返回相同运行身份（设计书 §8、§10）。
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any, Mapping

from pydantic import ValidationError

from core.quant.errors import StrategyValidationError
from core.quant.factors.registry import resolve as resolve_factor
from core.quant.strategy.models import (
    StrategySpec,
    collect_leaf_conditions,
)

#: 组合分数字段依赖的三个主因子（设计书 §7.6 / §8 首批实验矩阵）。
COMPOSITE_SCORE_FIELD = "composite_score"
COMPOSITE_SOURCE_FACTORS = ("zg.b1", "zg.brick", "price_volume.double_up_five")
COMPOSITE_SOURCE_COLUMN = "score_0_100"
ENTRY_SCORE_FIELD = "entry_score"


def load_strategy(path: str | Path) -> StrategySpec:
    """从 JSON 文件加载并校验策略；文件不存在或 JSON 非法直接失败。"""
    file_path = Path(path)
    if not file_path.is_file():
        raise StrategyValidationError(f"strategy file not found: {file_path}")
    try:
        payload = json.loads(file_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as error:
        raise StrategyValidationError(
            f"invalid JSON in {file_path}: {error}"
        ) from error
    return parse_strategy(payload)


def parse_strategy(payload: Mapping[str, Any]) -> StrategySpec:
    """解析并校验策略字典（含因子与字段引用校验）。"""
    if not isinstance(payload, Mapping):
        raise StrategyValidationError("strategy payload must be a JSON object")
    try:
        spec = StrategySpec.model_validate(dict(payload))
    except ValidationError as error:
        raise StrategyValidationError(
            f"invalid strategy spec: {error}"
        ) from error
    _validate_references(spec)
    return spec


def _resolve_output_columns(name: str, version: str | None) -> tuple[set[str], str]:
    try:
        definition = resolve_factor(name, version)
    except Exception as error:  # noqa: BLE001 - 统一转为策略校验错误
        raise StrategyValidationError(
            f"unknown factor {name!r} (version={version!r})"
        ) from error
    return {c.name for c in definition.output_columns}, definition.name


def _validate_references(spec: StrategySpec) -> None:
    """校验条件树与排序引用的字段都可由策略的因子集合提供。"""
    available: dict[str, set[str]] = {}
    for factor_ref in spec.factors:
        columns, canonical_name = _resolve_output_columns(factor_ref.name, factor_ref.version)
        available[factor_ref.name] = columns
        # 规范名（如 zg.b1）也可引用，便于两种写法混用时定位错误。
        if canonical_name not in available:
            available[canonical_name] = columns

    referenced = _referenced_fields(spec)
    for field_name in sorted(referenced):
        if field_name == ENTRY_SCORE_FIELD:
            missing_scores = [
                factor_ref.name
                for factor_ref in spec.factors
                if COMPOSITE_SOURCE_COLUMN
                not in available[factor_ref.name]
            ]
            if missing_scores:
                raise StrategyValidationError(
                    f"{ENTRY_SCORE_FIELD} requires score_0_100 from every "
                    f"declared factor, missing: {missing_scores}"
                )
            continue
        if field_name == COMPOSITE_SCORE_FIELD:
            missing = [f for f in COMPOSITE_SOURCE_FACTORS if f not in available]
            if missing:
                raise StrategyValidationError(
                    f"{COMPOSITE_SCORE_FIELD} requires factors "
                    f"{list(COMPOSITE_SOURCE_FACTORS)}, missing: {missing}"
                )
            continue
        if "." not in field_name:
            raise StrategyValidationError(
                f"field {field_name!r} must be '<factor>.<column>' or "
                f"'{COMPOSITE_SCORE_FIELD}' or '{ENTRY_SCORE_FIELD}'"
            )
        ref, _, column = field_name.rpartition(".")
        if ref not in available:
            raise StrategyValidationError(
                f"field {field_name!r} references unknown factor {ref!r}; "
                f"declared: {sorted(available)}"
            )
        if column not in available[ref]:
            raise StrategyValidationError(
                f"factor {ref!r} has no output column {column!r}; "
                f"available: {sorted(available[ref])}"
            )


def _referenced_fields(spec: StrategySpec) -> set[str]:
    fields: set[str] = set()
    for tree in (spec.entry, spec.exit):
        if tree is None:
            continue
        for leaf in collect_leaf_conditions(tree):
            fields.add(leaf.field)
    if spec.ranking is not None:
        fields.add(spec.ranking.field)
    return fields


def canonical_json(spec: StrategySpec) -> str:
    """规范化 JSON：键排序、去除 None 字段，与文件键序无关。"""
    payload = spec.model_dump(mode="json", by_alias=True, exclude_none=True)
    return json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def strategy_hash(spec: StrategySpec) -> str:
    """策略哈希：规范化 JSON 的 SHA-256。"""
    return hashlib.sha256(canonical_json(spec).encode("utf-8")).hexdigest()


def run_identity(
    spec: StrategySpec,
    data_version: str,
    engine_version: str,
    seed: int,
) -> str:
    """运行身份：策略哈希 + 数据版本 + 引擎版本 + 种子。"""
    payload = json.dumps(
        {
            "strategy_hash": strategy_hash(spec),
            "data_version": data_version,
            "engine_version": engine_version,
            "seed": int(seed),
        },
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()
