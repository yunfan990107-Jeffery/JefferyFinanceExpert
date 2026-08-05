from __future__ import annotations

from collections.abc import Mapping
from copy import deepcopy
from datetime import datetime
from typing import Annotated, Any, Literal, Self

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    JsonValue,
    StringConstraints,
    model_validator,
)

Horizon = Literal["short", "medium", "long"]
ActionType = Literal["initial_buy", "add", "reduce", "take_profit", "stop_loss", "exit"]
AdviceScope = Literal["general", "personalized"]
NonBlankStr = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]

_EXPECTED_HORIZONS = frozenset({"short", "medium", "long"})


class StrictModel(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        strict=True,
        allow_inf_nan=False,
        frozen=True,
        revalidate_instances="always",
    )

    def model_copy(
        self,
        *,
        update: Mapping[str, Any] | None = None,
        deep: bool = False,
    ) -> Self:
        if update is None:
            return super().model_copy(deep=deep)

        values = self.model_dump(mode="python", round_trip=True)
        updates = dict(update)
        if deep:
            values = deepcopy(values)
            updates = deepcopy(updates)
        values.update(updates)
        return type(self).model_validate(values)


class SourceStamp(StrictModel):
    name: str
    as_of: str
    fetched_at: datetime
    url: str = ""


class Evidence(StrictModel):
    kind: Literal[
        "technical",
        "fundamental",
        "valuation",
        "industry_macro",
        "news_event",
        "portfolio",
        "risk",
    ]
    summary: NonBlankStr
    source: NonBlankStr
    as_of: NonBlankStr
    url: str = ""


class PriceRange(StrictModel):
    low: float = Field(gt=0)
    high: float = Field(gt=0)

    @model_validator(mode="after")
    def bounds_are_ordered(self):
        if self.low > self.high:
            raise ValueError("price range low must be <= high")
        return self


class InvalidationRule(StrictModel):
    kind: Literal[
        "price_below",
        "price_above",
        "new_financials",
        "major_event",
        "zg_reversal",
        "portfolio_limit",
        "manual",
    ]
    description: NonBlankStr
    threshold: float | None = None

    @model_validator(mode="after")
    def price_rule_has_positive_threshold(self):
        if self.kind in {"price_below", "price_above"}:
            if self.threshold is None or self.threshold <= 0:
                raise ValueError("price invalidation rules require a positive threshold")
        return self


class TradeAction(StrictModel):
    action: ActionType
    price_range: PriceRange
    triggers: list[NonBlankStr] = Field(min_length=1)
    position_delta_pct: float = Field(ge=-100, le=100)
    reasons: list[Evidence] = Field(min_length=1)
    invalidation_conditions: list[InvalidationRule] = Field(min_length=1)
    confidence: float = Field(ge=0, le=1)
    horizon: Horizon
    scope: AdviceScope

    @model_validator(mode="after")
    def position_delta_matches_action(self):
        if self.action in {"initial_buy", "add"} and self.position_delta_pct <= 0:
            raise ValueError("buy actions require a positive position delta")
        sell_actions = {"reduce", "take_profit", "stop_loss", "exit"}
        if self.action in sell_actions and self.position_delta_pct >= 0:
            raise ValueError("sell actions require a negative position delta")
        return self


class QualityGate(StrictModel):
    passed: bool
    score: int = Field(ge=0, le=100)
    missing_items: list[str] = Field(default_factory=list)
    stale_items: list[str] = Field(default_factory=list)
    conflicts: list[str] = Field(default_factory=list)
    blocked_horizons: list[Horizon] = Field(default_factory=list)


class ZgSignal(StrictModel):
    name: str
    version: str
    hit: bool
    strength: float
    horizon: Horizon
    values: dict[str, JsonValue]
    trigger_rule: str
    invalidation_condition: str
    as_of: str


class AnalyzerResult(StrictModel):
    dimension: Literal["technical", "fundamental", "industry_macro", "news_event"]
    score: int = Field(ge=0, le=100)
    summary: str
    evidence: list[Evidence]
    risks: list[str]
    details: str
    failed: bool = False
    error: str = ""


class HorizonDecision(StrictModel):
    horizon: Horizon
    one_sentence_advice: str
    confidence: float = Field(ge=0, le=1)
    general_trade_plan: list[TradeAction]
    personalized_trade_plan: list[TradeAction]
    fundamental_overview: str
    external_news_impact: str
    key_reasons: list[Evidence]
    main_risks: list[str]
    invalidation_conditions: list[InvalidationRule]

    @model_validator(mode="after")
    def trade_plans_match_decision(self):
        for action in self.general_trade_plan:
            if action.scope != "general":
                raise ValueError("general trade plan actions require general scope")
            if action.horizon != self.horizon:
                raise ValueError("general trade plan action horizon must match decision horizon")
        for action in self.personalized_trade_plan:
            if action.scope != "personalized":
                raise ValueError("personalized trade plan actions require personalized scope")
            if action.horizon != self.horizon:
                raise ValueError(
                    "personalized trade plan action horizon must match decision horizon"
                )
        return self


class ReportDetails(StrictModel):
    technical: str
    fundamental: str
    industry_macro: str
    news_events: str
    devil_advocate: str
    risk_review: str


class ResearchReport(StrictModel):
    report_id: str
    code: str
    name: str
    generated_at: datetime
    data_as_of: str
    financial_as_of: str
    snapshot_hash: str
    status: Literal["valid", "blocked", "expired", "invalidated"]
    quality_gate: QualityGate
    z_ge_signals: list[ZgSignal]
    horizons: dict[Horizon, HorizonDecision]
    details: ReportDetails
    sources: list[SourceStamp]
    expires_at: dict[Horizon, datetime]
    invalidation_reason: str = ""

    @model_validator(mode="after")
    def horizon_data_is_complete_and_consistent(self):
        if set(self.horizons) != _EXPECTED_HORIZONS:
            raise ValueError("horizons must contain exactly short, medium, and long")
        if set(self.expires_at) != _EXPECTED_HORIZONS:
            raise ValueError("expires_at must contain exactly short, medium, and long")
        for horizon, decision in self.horizons.items():
            if decision.horizon != horizon:
                raise ValueError("decision horizon must match its horizons key")
            actions = decision.general_trade_plan + decision.personalized_trade_plan
            if any(action.horizon != horizon for action in actions):
                raise ValueError("trade action horizon must match its horizons key")
        return self


class ResearchJob(StrictModel):
    job_id: str
    code: str
    status: Literal["queued", "running", "blocked", "complete", "failed"]
    stage: Literal[
        "snapshot",
        "quality_gate",
        "z_ge",
        "analyzers",
        "decision",
        "persist",
        "complete",
    ]
    progress: int = Field(ge=0, le=100)
    report_id: str = ""
    error: str = ""
    created_at: datetime
    updated_at: datetime
