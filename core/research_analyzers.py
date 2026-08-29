"""Independent fact-grounded research analyzers."""

from __future__ import annotations

import asyncio
import json
import logging

from pydantic import ValidationError

from core.llm_client import achat, load_role
from core.research_models import AnalyzerResult, ZgSignal
from core.research_snapshot import ResearchSnapshot

logger = logging.getLogger(__name__)

DIMENSIONS = ("technical", "fundamental", "industry_macro", "news_event")


def _sources_for(snapshot: ResearchSnapshot, *blocks: str) -> list[dict]:
    prefixes = tuple(f"{block}:" for block in blocks)
    return [
        source.model_dump(mode="json")
        for source in snapshot.sources
        if source.name.startswith(prefixes)
    ]


def _dimension_snapshot(snapshot: ResearchSnapshot, dimension: str) -> dict:
    common = {
        "code": snapshot.code,
        "name": snapshot.name,
        "price": dict(snapshot.price),
        "risk_profile": snapshot.risk_profile,
        "data_conflicts": list(snapshot.data_conflicts),
        "captured_at": snapshot.captured_at.isoformat(),
    }
    if dimension == "technical":
        return {
            **common,
            "kline": [dict(bar) for bar in snapshot.kline[-120:]],
            "portfolio": dict(snapshot.portfolio),
            "sources": _sources_for(snapshot, "identity", "kline", "portfolio"),
        }
    if dimension == "fundamental":
        return {
            **common,
            "fundamentals": dict(snapshot.fundamentals),
            "valuation": dict(snapshot.valuation),
            "sources": _sources_for(snapshot, "identity", "fundamentals", "valuation"),
        }
    if dimension == "industry_macro":
        return {
            **common,
            "industry_macro": dict(snapshot.industry_macro),
            "sources": _sources_for(snapshot, "identity", "industry_macro"),
        }
    return {
        **common,
        "news_events": [dict(item) for item in snapshot.news_events],
        "industry_macro": dict(snapshot.industry_macro),
        "sources": _sources_for(snapshot, "identity", "news_events", "industry_macro"),
    }


def _system_prompt(dimension: str) -> str:
    if dimension == "technical":
        return (
            "你是A股技术面研究分析器。只使用输入快照中的K线数据和z_ge_signals字段，输出严格JSON；"
            "事实必须引用具体数值，不直接生成最终买卖指令。\n\n"
            "=== Z哥交易体系知识库 ===\n"
            + load_role("zg_knowledge.md")
        )
    if dimension == "fundamental":
        return (
            load_role("fundamental_knowledge.md")
        )
    if dimension == "industry_macro":
        return (
            "你是A股行业宏观研究分析器。只使用输入快照中的行业和宏观数据，输出严格JSON。\n\n"
            "## 分析框架\n"
            "- 行业景气度：上升/平台/下降周期。政策支持加分，政策打压减分\n"
            "- 板块轮动规律：牛初金融券商→牛中周期制造→牛末消费防御→熊市现金\n"
            "- 宏观指标：PMI>50=扩张；M2增速>名义GDP=流动性宽松；利率下行利好成长股\n"
            "- 行业强度：行业指数>大盘=资金流入\n\n"
            "## 任务\n给出0-100评分，分析：政策环境、周期位置、流动性、行业相对强度。\n"
            "## 输出\n结合宏观数据；risks列出宏观风险；不输出买卖指令。"
        )
    return (
        "你是A股新闻事件研究分析器。只使用输入快照中的news_events数据，输出严格JSON。\n\n"
        "## 分析框架\n"
        "- 重要性：重大(重组/并购/处罚/ST) > 中等(财报超预期/政策/增减持) > 轻微(公告/传闻)\n"
        "- 情绪：正面/中性/负面，区分短期(1-3天)和中长期(3-12月)影响\n"
        "- 一致性：多条新闻一致看多/空 > 意见分歧 > 无新闻\n"
        "- 可验证性：官方公告 > 分析师研报 > 市场传闻\n\n"
        "## 任务\n给出0-100评分，分析：重要新闻及影响方向、情绪一致性、事件可验证性、中长期影响。\n"
        "## 输出\n引用新闻具体标题/来源；risks列出事件风险；不输出买卖指令。"
    )


def _user_prompt(
    snapshot: ResearchSnapshot,
    signals: list[ZgSignal],
    dimension: str,
) -> str:
    payload = {
        "dimension": dimension,
        "snapshot": _dimension_snapshot(snapshot, dimension),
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
            thinking="disabled",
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
