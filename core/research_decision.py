"""Multi-horizon synthesis and deterministic investment guardrails."""

from __future__ import annotations

import json
from collections.abc import Iterable

from pydantic import ValidationError

from core.llm_client import achat, load_role
from core.research_models import (
    AnalyzerResult,
    HorizonDecision,
    QualityGate,
    ResearchReport,
    TradeAction,
    ZgSignal,
)
from core.research_snapshot import ResearchSnapshot

DEFAULT_WEIGHTS = {
    "short": {
        "technical": 0.40,
        "fundamental": 0.15,
        "valuation": 0.05,
        "industry_macro": 0.15,
        "news_event": 0.25,
    },
    "medium": {
        "technical": 0.20,
        "fundamental": 0.30,
        "valuation": 0.20,
        "industry_macro": 0.15,
        "news_event": 0.15,
    },
    "long": {
        "technical": 0.05,
        "fundamental": 0.40,
        "valuation": 0.20,
        "industry_macro": 0.25,
        "news_event": 0.10,
    },
}

_FATAL_RISK_TERMS = (
    "财务造假",
    "退市",
    "重大监管",
    "不可交易",
    "流动性枯竭",
    "关键来源冲突",
)


class DecisionValidationError(ValueError):
    """The synthesizer did not return the strict report contract."""


def risk_limit(risk_profile: str) -> float:
    return {"conservative": 15.0, "balanced": 25.0, "aggressive": 35.0}.get(
        risk_profile, 25.0
    )


def _all_risk_text(report: ResearchReport) -> Iterable[str]:
    yield report.details.risk_review
    yield from report.quality_gate.conflicts
    for decision in report.horizons.values():
        yield from decision.main_risks


def has_fatal_risk(report: ResearchReport) -> bool:
    return any(
        term in text
        for text in _all_risk_text(report)
        for term in _FATAL_RISK_TERMS
    )


def _scale_personalized_buys(
    actions: list[TradeAction],
    remaining: float,
) -> list[TradeAction]:
    requested = sum(action.position_delta_pct for action in actions if action.position_delta_pct > 0)
    if not requested:
        return actions
    if remaining <= 0:
        return [action for action in actions if action.position_delta_pct < 0]
    scale = min(1.0, remaining / requested)
    scaled: list[TradeAction] = []
    for action in actions:
        if action.position_delta_pct <= 0:
            scaled.append(action)
            continue
        delta = round(action.position_delta_pct * scale, 2)
        if delta > 0:
            scaled.append(action.model_copy(update={"position_delta_pct": delta}))
    return scaled


def enforce_decision_rules(
    report: ResearchReport,
    current_position_pct: float = 0.0,
    max_position_pct: float = 25.0,
) -> ResearchReport:
    remaining = max(0.0, max_position_pct - max(0.0, current_position_pct))
    horizons: dict[str, HorizonDecision] = {}
    blocked = set(report.quality_gate.blocked_horizons)
    fatal = has_fatal_risk(report)

    for horizon, decision in report.horizons.items():
        if horizon in blocked:
            horizons[horizon] = decision.model_copy(
                update={
                    "general_trade_plan": [],
                    "personalized_trade_plan": [],
                    "one_sentence_advice": "数据质量不足，暂停明确买卖建议。",
                    "confidence": min(decision.confidence, 0.3),
                }
            )
            continue
        if fatal:
            horizons[horizon] = decision.model_copy(
                update={
                    "general_trade_plan": [],
                    "personalized_trade_plan": [],
                    "one_sentence_advice": "检测到重大风险，暂停买卖并等待风险解除。",
                    "confidence": min(decision.confidence, 0.2),
                }
            )
            continue
        horizons[horizon] = decision.model_copy(
            update={
                "personalized_trade_plan": _scale_personalized_buys(
                    decision.personalized_trade_plan, remaining
                )
            }
        )

    updates = {"horizons": horizons}
    if fatal:
        updates.update(
            {
                "status": "blocked",
                "invalidation_reason": "检测到重大风险，明确建议已暂停",
            }
        )
    return report.model_copy(update=updates)


def _clean_json_fence(raw: str) -> str:
    cleaned = raw.strip()
    if cleaned.startswith("```json"):
        cleaned = cleaned[7:]
    elif cleaned.startswith("```"):
        cleaned = cleaned[3:]
    if cleaned.endswith("```"):
        cleaned = cleaned[:-3]
    return cleaned.strip()


async def synthesize_report(
    snapshot: ResearchSnapshot,
    gate: QualityGate,
    signals: list[ZgSignal],
    analyzer_results: list[AnalyzerResult],
) -> ResearchReport:
    system_prompt = (
        "你是A股多周期综合决策引擎。基于四个维度分析器的结论、Z哥战法信号和数据质量审核结果，"
        "生成严格 ResearchReport JSON。\n\n"
        "## 多周期权重（自动应用，不需要你计算）\n"
        f"{json.dumps(DEFAULT_WEIGHTS, ensure_ascii=False, indent=2)}\n\n"
        "## 规则\n"
        "- 不得编造分析器未提及的事实或数据\n"
        "- 每个买卖点必须包含：价格区间、触发条件、证据（引用哪个分析器的哪个结论）、"
        "仓位变动%、失效条件\n"
        "- 短/中/长期的置信度必须独立评估\n"
        "- 反方观点和风险评估必须整合到报告各周期中\n\n"
        "## 反方论证与风险控制要求\n"
        f"{load_role('devil_advocate.md')}\n\n"
        f"{load_role('risk_control.md')}"
    )
    user_payload = {
        "snapshot": snapshot.model_dump(mode="json", exclude={"kline"}),
        "quality_gate": gate.model_dump(mode="json"),
        "z_ge_signals": [signal.model_dump(mode="json") for signal in signals],
        "analyzers": [result.model_dump(mode="json") for result in analyzer_results],
        "weights": DEFAULT_WEIGHTS,
        "output_schema": ResearchReport.model_json_schema(),
    }
    raw = await achat(
        system_prompt,
        json.dumps(user_payload, ensure_ascii=False),
        max_tokens=6000,
        json_mode=True,
        thinking="disabled",
    )
    try:
        report = ResearchReport.model_validate_json(_clean_json_fence(raw))
    except (ValidationError, json.JSONDecodeError, TypeError, ValueError) as exc:
        raise DecisionValidationError("DECISION_INVALID_OUTPUT") from exc

    report = report.model_copy(update={"quality_gate": gate, "z_ge_signals": signals})
    return enforce_decision_rules(
        report,
        current_position_pct=float(snapshot.portfolio.get("position_pct", 0) or 0),
        max_position_pct=risk_limit(snapshot.risk_profile),
    )
