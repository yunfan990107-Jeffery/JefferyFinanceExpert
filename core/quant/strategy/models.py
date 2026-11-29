"""策略规格 Pydantic 模型：JSON 策略与 AND/OR/NOT 条件树。

策略是受版本控制的 JSON，不允许执行任意 Python 表达式。条件树叶子只支持
已注册因子的输出字段与比较运算；组合节点只支持 all（AND）、any（OR）、
not（NOT）。
"""
from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


ComparisonOp = Literal["eq", "ne", "gt", "gte", "lt", "lte"]

#: v1 支持的信号/成交时点（设计书 §8：close 出信号、next_open 撮合）。
SIGNAL_AT_VALUES = ("close",)
FILL_AT_VALUES = ("next_open", "same_close")
ENTRY_FILL_AT_VALUES = (
    "next_open",
    "same_close",
    "same_close_with_limit_fallback",
)
EXIT_FILL_AT_VALUES = ("next_open", "same_close")

#: v1 已知股票池标识（由数据层 Q1 构建，策略只引用）。
KNOWN_UNIVERSES = ("current_mainboard_non_st",)

#: v1 已知退出策略（规则实现属于撮合引擎 Q4，此处只做引用校验）。
KNOWN_EXIT_PROFILES = (
    "trend_risk_v1",
    "brick_reversal_v1",
    "ma5_failure_v1",
    "zg_swing_v1",
    "zg_brick_v1",
    "zg_standard_v2",
    "zg_brick_ultrashort_v2",
    "zg_3221_v1",
    "zg_brick_3221_ultrashort_v1",
)


class FactorRef(BaseModel):
    """对已注册因子的引用；name 兼容 ``zg.b1`` 或 ``zg.b1.v1`` 两种写法。"""

    model_config = ConfigDict(extra="forbid")

    name: str
    version: str | None = None
    params: dict[str, Any] = Field(default_factory=dict)

    @property
    def ref(self) -> str:
        """策略内字段引用使用的精确名称（即 spec 中书写的 name）。"""
        return self.name


class Condition(BaseModel):
    """条件树节点：叶子（field/op/value）或组合节点（all/any/not）二选一。"""

    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    field: str | None = None
    op: ComparisonOp | None = None
    value: float | bool | None = None
    all: list["Condition"] | None = None
    any: list["Condition"] | None = None
    not_: "Condition | None" = Field(default=None, alias="not")

    @model_validator(mode="after")
    def _validate_node_shape(self) -> "Condition":
        group_fields = [
            name
            for name, value in (
                ("all", self.all),
                ("any", self.any),
                ("not", self.not_),
            )
            if value is not None
        ]
        if len(group_fields) > 1:
            raise ValueError(
                f"condition node cannot combine {group_fields}"
            )
        if group_fields:
            if self.field is not None or self.op is not None or self.value is not None:
                raise ValueError(
                    "condition node cannot mix group and leaf attributes"
                )
            if group_fields[0] in ("all", "any") and not getattr(self, group_fields[0]):
                raise ValueError(
                    f"{group_fields[0]} group cannot be empty"
                )
            return self

        if self.field is None or self.op is None or self.value is None:
            raise ValueError(
                "leaf condition requires field, op and value"
            )
        if isinstance(self.value, bool) and self.op not in ("eq", "ne"):
            raise ValueError(
                f"boolean value only supports eq/ne, got {self.op}"
            )
        return self


class RankingSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    field: str
    direction: Literal["desc", "asc"] = "desc"


class PortfolioSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    max_positions: int = Field(gt=0)
    target_weight: float = Field(gt=0.0, le=1.0)
    initial_capital: float | None = Field(default=None, gt=0.0)


class ExecutionSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    signal_at: str = "close"
    fill_at: str = "next_open"
    entry_fill_at: str | None = None
    exit_fill_at: str | None = None

    @property
    def effective_entry_fill_at(self) -> str:
        return self.entry_fill_at or self.fill_at

    @property
    def effective_exit_fill_at(self) -> str:
        return self.exit_fill_at or self.fill_at

    @field_validator("signal_at")
    @classmethod
    def _check_signal_at(cls, value: str) -> str:
        if value not in SIGNAL_AT_VALUES:
            raise ValueError(
                f"signal_at must be one of {SIGNAL_AT_VALUES}, got {value!r}"
            )
        return value

    @field_validator("fill_at")
    @classmethod
    def _check_fill_at(cls, value: str) -> str:
        if value not in FILL_AT_VALUES:
            raise ValueError(
                f"fill_at must be one of {FILL_AT_VALUES}, got {value!r}"
            )
        return value

    @field_validator("entry_fill_at")
    @classmethod
    def _check_entry_fill_at(cls, value: str | None) -> str | None:
        if value is not None and value not in ENTRY_FILL_AT_VALUES:
            raise ValueError(
                "entry_fill_at must be one of "
                f"{ENTRY_FILL_AT_VALUES}, got {value!r}"
            )
        return value

    @field_validator("exit_fill_at")
    @classmethod
    def _check_exit_fill_at(cls, value: str | None) -> str | None:
        if value is not None and value not in EXIT_FILL_AT_VALUES:
            raise ValueError(
                "exit_fill_at must be one of "
                f"{EXIT_FILL_AT_VALUES}, got {value!r}"
            )
        return value


class StrategySpec(BaseModel):
    """完整策略规格（设计书 §8 示例形状）。"""

    model_config = ConfigDict(extra="forbid")

    strategy_id: str
    version: str
    universe: str
    factors: list[FactorRef]
    entry: Condition
    exit: Condition | None = None
    exit_profile: str | None = None
    ranking: RankingSpec | None = None
    portfolio: PortfolioSpec | None = None
    execution: ExecutionSpec = Field(default_factory=ExecutionSpec)

    @field_validator("strategy_id")
    @classmethod
    def _check_id(cls, value: str) -> str:
        if not value or not value.strip():
            raise ValueError("strategy_id must be non-empty")
        return value

    @field_validator("version")
    @classmethod
    def _check_version(cls, value: str) -> str:
        parts = value.split(".")
        if len(parts) != 3 or not all(p.isdigit() for p in parts):
            raise ValueError(
                f"strategy version must be semver, got {value!r}"
            )
        return value

    @field_validator("universe")
    @classmethod
    def _check_universe(cls, value: str) -> str:
        if value not in KNOWN_UNIVERSES:
            raise ValueError(
                f"unknown universe {value!r}; known: {list(KNOWN_UNIVERSES)}"
            )
        return value

    @field_validator("exit_profile")
    @classmethod
    def _check_exit_profile(cls, value: str | None) -> str | None:
        if value is not None and value not in KNOWN_EXIT_PROFILES:
            raise ValueError(
                f"unknown exit profile {value!r}; known: {list(KNOWN_EXIT_PROFILES)}"
            )
        return value

    @model_validator(mode="after")
    def _check_factors(self) -> "StrategySpec":
        if not self.factors:
            raise ValueError("strategy requires at least one factor")
        names = [f.name for f in self.factors]
        if len(names) != len(set(names)):
            raise ValueError(
                f"duplicate factor references: {names}"
            )
        return self


def collect_leaf_conditions(condition: Condition) -> list[Condition]:
    """深度优先收集条件树全部叶子。"""
    leaves: list[Condition] = []
    if condition.all is not None:
        for child in condition.all:
            leaves.extend(collect_leaf_conditions(child))
    elif condition.any is not None:
        for child in condition.any:
            leaves.extend(collect_leaf_conditions(child))
    elif condition.not_ is not None:
        leaves.extend(collect_leaf_conditions(condition.not_))
    else:
        leaves.append(condition)
    return leaves


def collect_referenced_fields(condition: Condition | None) -> set[str]:
    """收集条件树引用的全部字段（含排序字段由调用方补充）。"""
    if condition is None:
        return set()
    return {leaf.field for leaf in collect_leaf_conditions(condition)}
