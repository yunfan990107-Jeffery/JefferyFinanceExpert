from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

Horizon = Literal["short", "medium", "long"]
ActionType = Literal["initial_buy", "add", "reduce", "take_profit", "stop_loss", "exit"]
AdviceScope = Literal["general", "personalized"]


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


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
    summary: str = Field(min_length=1)
    source: str = Field(min_length=1)
    as_of: str = Field(min_length=1)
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
    description: str = Field(min_length=1)
    threshold: float | None = None


class TradeAction(StrictModel):
    action: ActionType
    price_range: PriceRange
    triggers: list[str] = Field(min_length=1)
    position_delta_pct: float = Field(ge=-100, le=100)
    reasons: list[Evidence] = Field(min_length=1)
    invalidation_conditions: list[InvalidationRule] = Field(min_length=1)
    confidence: float = Field(ge=0, le=1)
    horizon: Horizon
    scope: AdviceScope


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
    values: dict[str, object]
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
