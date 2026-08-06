"""Independent fact-grounded research analyzers."""

from __future__ import annotations

import asyncio
import json
import logging

from pydantic import ValidationError

from core.llm_client import achat
from core.research_models import AnalyzerResult, ZgSignal
from core.research_snapshot import ResearchSnapshot

logger = logging.getLogger(__name__)

DIMENSIONS = ("technical", "fundamental", "industry_macro", "news_event")


def _system_prompt(dimension: str) -> str:
    return (
        f"你是A股研究分析器:{dimension}。只使用输入快照，输出严格JSON；"
        "事实必须引用来源，不直接生成最终买卖指令。"
    )


def _user_prompt(
    snapshot: ResearchSnapshot,
    signals: list[ZgSignal],
    dimension: str,
) -> str:
    payload = {
        "dimension": dimension,
        "snapshot": snapshot.model_dump(mode="json"),
        "z_ge_signals": [signal.model_dump(mode="json") for signal in signals],
        "output_schema": AnalyzerResult.model_json_schema(),
    }
    return json.dumps(payload, ensure_ascii=False)


def _clean_json_fence(raw: str) -> str:
    cleaned = raw.strip()
    if cleaned.startswith("```json"):
        cleaned = cleaned[7:]
    elif cleaned.startswith("```"):
        cleaned = cleaned[3:]
    if cleaned.endswith("```"):
        cleaned = cleaned[:-3]
    return cleaned.strip()


async def _run_one(
    snapshot: ResearchSnapshot,
    signals: list[ZgSignal],
    dimension: str,
) -> AnalyzerResult:
    try:
        raw = await achat(
            _system_prompt(dimension),
            _user_prompt(snapshot, signals, dimension),
            max_tokens=1200,
            json_mode=True,
        )
        result = AnalyzerResult.model_validate_json(_clean_json_fence(raw))
        if result.dimension != dimension:
            raise ValueError("analyzer dimension mismatch")
        return result
    except (ValidationError, json.JSONDecodeError, TypeError, ValueError) as exc:
        logger.warning("Research analyzer %s returned invalid output: %s", dimension, exc)
        return AnalyzerResult(
            dimension=dimension,
            score=0,
            summary="分析器返回无效",
            evidence=[],
            risks=[],
            details="",
            failed=True,
            error="ANALYZER_INVALID_OUTPUT",
        )


async def run_analyzers(
    snapshot: ResearchSnapshot,
    signals: list[ZgSignal],
) -> list[AnalyzerResult]:
    results = await asyncio.gather(
        *(_run_one(snapshot, signals, dimension) for dimension in DIMENSIONS)
    )
    return list(results)
