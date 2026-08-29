"""策略求值器：信号帧构建、条件树求值与横截面排序。

- 信号帧：按 ``(ts_code, trade_date)`` 对齐的面板，列为 ``<因子引用>.<输出列>``；
  策略引用 ``composite_score`` 时由三大主因子分数按 1/3 权重合成。
- 条件树求值采用 Kleene 三值逻辑：字段缺失（NaN/NA）传播为 NA，
  不把空值当 False（设计书 §13）。
"""
from __future__ import annotations

import operator
from pathlib import Path

import pandas as pd

from core.quant.errors import StrategyValidationError
from core.quant.factors.cache import (
    factor_cache_path,
    read_factor_cache,
    write_factor_cache,
)
from core.quant.factors.registry import compute_factor, resolve as resolve_factor
from core.quant.factors import scoring
from core.quant.strategy.loader import (
    COMPOSITE_SCORE_FIELD,
    COMPOSITE_SOURCE_COLUMN,
    COMPOSITE_SOURCE_FACTORS,
    ENTRY_SCORE_FIELD,
)
from core.quant.strategy.models import Condition, StrategySpec

INDEX_COLUMNS = ["ts_code", "trade_date"]

_OPS = {
    "eq": operator.eq,
    "ne": operator.ne,
    "gt": operator.gt,
    "gte": operator.ge,
    "lt": operator.lt,
    "lte": operator.le,
}


def build_signal_frame(
    spec: StrategySpec,
    bars: pd.DataFrame,
    cache_dir: Path | None = None,
) -> pd.DataFrame:
    """计算策略全部因子并按 (ts_code, trade_date) 对齐为信号帧。"""
    frames: list[pd.DataFrame] = []
    columns: dict[str, str] = {}  # 信号列名 -> 来源因子引用

    for factor_ref in spec.factors:
        definition = resolve_factor(factor_ref.name, factor_ref.version)
        computed = None
        cache_path = None
        if cache_dir is not None:
            cache_path = factor_cache_path(
                Path(cache_dir), definition, bars, factor_ref.params
            )
            computed = read_factor_cache(cache_path)
        if computed is None:
            computed = compute_factor(definition, bars, factor_ref.params)
            if cache_path is not None:
                write_factor_cache(cache_path, computed)
        computed = computed.set_index(INDEX_COLUMNS)
        renamed = computed.rename(
            columns={c: f"{factor_ref.name}.{c}" for c in computed.columns}
        )
        for column in renamed.columns:
            if column in columns:
                raise StrategyValidationError(
                    f"duplicate signal column {column!r}"
                )
            columns[column] = factor_ref.name
        frames.append(renamed)

    if frames:
        frame = frames[0]
        for other in frames[1:]:
            frame = frame.join(other, how="outer")
        frame = frame.reset_index()
    else:
        frame = pd.DataFrame(columns=INDEX_COLUMNS)

    if COMPOSITE_SCORE_FIELD in _referenced_fields(spec):
        frame[COMPOSITE_SCORE_FIELD] = _compute_composite(
            frame, spec, columns
        )
    if ENTRY_SCORE_FIELD in _referenced_fields(spec):
        frame[ENTRY_SCORE_FIELD] = _compute_entry_score(frame, spec)
    return frame


def _compute_entry_score(
    frame: pd.DataFrame, spec: StrategySpec
) -> pd.Series:
    score_columns = [
        f"{factor_ref.name}.{COMPOSITE_SOURCE_COLUMN}"
        for factor_ref in spec.factors
    ]
    return frame[score_columns].astype(float).mean(axis=1, skipna=False)


def _compute_composite(
    frame: pd.DataFrame, spec: StrategySpec, columns: dict[str, str]
) -> pd.Series:
    sources = []
    for canonical in COMPOSITE_SOURCE_FACTORS:
        ref = _find_ref_for_canonical(spec, canonical)
        column = f"{ref}.{COMPOSITE_SOURCE_COLUMN}"
        if column not in frame.columns:
            raise StrategyValidationError(
                f"composite score requires column {column!r}"
            )
        sources.append(frame[column].astype(float))
    return scoring.composite_score(*sources)


def _find_ref_for_canonical(spec: StrategySpec, canonical: str) -> str:
    for factor_ref in spec.factors:
        definition = resolve_factor(factor_ref.name, factor_ref.version)
        if definition.name == canonical:
            return factor_ref.name
    raise StrategyValidationError(
        f"composite score requires factor {canonical!r} in strategy"
    )


def _referenced_fields(spec: StrategySpec) -> set[str]:
    fields: set[str] = set()
    from core.quant.strategy.models import collect_leaf_conditions

    for tree in (spec.entry, spec.exit):
        if tree is None:
            continue
        for leaf in collect_leaf_conditions(tree):
            fields.add(leaf.field)
    if spec.ranking is not None:
        fields.add(spec.ranking.field)
    return fields


def evaluate_condition(condition: Condition, frame: pd.DataFrame) -> pd.Series:
    """对信号帧求值条件树，返回可空布尔 Series（索引与 frame 相同）。"""
    if condition.all is not None:
        result = None
        for child in condition.all:
            child_result = evaluate_condition(child, frame)
            result = child_result if result is None else (result & child_result)
        assert result is not None
        return _as_boolean(result)

    if condition.any is not None:
        result = None
        for child in condition.any:
            child_result = evaluate_condition(child, frame)
            result = child_result if result is None else (result | child_result)
        assert result is not None
        return _as_boolean(result)

    if condition.not_ is not None:
        return _as_boolean(~evaluate_condition(condition.not_, frame))

    return _evaluate_leaf(condition, frame)


def _evaluate_leaf(condition: Condition, frame: pd.DataFrame) -> pd.Series:
    assert condition.field is not None and condition.op is not None
    if condition.field not in frame.columns:
        raise StrategyValidationError(
            f"unknown field {condition.field!r} in condition tree"
        )
    series = frame[condition.field]
    if isinstance(condition.value, bool):
        series = series.astype("boolean")
        compare = _OPS[condition.op]
        result = compare(series, condition.value)
        return _as_boolean(result)

    numeric = pd.to_numeric(series, errors="coerce")
    compare = _OPS[condition.op]
    result = compare(numeric, float(condition.value))
    # 数值比较结果在 NaN 处为 False，需要还原为 NA。
    result = result.astype("boolean").where(numeric.notna())
    return result


def _as_boolean(series: pd.Series) -> pd.Series:
    return series.astype("boolean")


def evaluate_entry(spec: StrategySpec, frame: pd.DataFrame) -> pd.Series:
    """入场信号；策略无 entry 时恒为 False。"""
    if spec.entry is None:
        return pd.Series(False, index=frame.index, dtype="boolean")
    return evaluate_condition(spec.entry, frame)


def evaluate_exit(spec: StrategySpec, frame: pd.DataFrame) -> pd.Series | None:
    """退出信号；策略未定义条件退出时返回 None（交给退出策略）。"""
    if spec.exit is None:
        return None
    return evaluate_condition(spec.exit, frame)


def rank(
    spec: StrategySpec, frame: pd.DataFrame, signal: pd.Series | None = None
) -> pd.DataFrame:
    """按排序字段排序信号帧；提供 signal 时只保留信号为 True 的行。

    排序稳定，NaN 排序值置于末尾。
    """
    work = frame
    if signal is not None:
        work = frame.copy()
        work["__signal__"] = signal.fillna(False).astype(bool).to_numpy()

    if spec.ranking is not None:
        field = spec.ranking.field
        if field not in frame.columns:
            raise StrategyValidationError(f"unknown ranking field {field!r}")
        ascending = spec.ranking.direction == "asc"
        na_position = "first" if ascending else "last"
        work = work.sort_values(
            field, ascending=ascending, kind="stable", na_position=na_position
        )

    if signal is not None:
        work = work[work["__signal__"]].drop(columns="__signal__")
    return work.reset_index(drop=True)
