"""工具注册表 + OpenAI function-calling schema。

"装 skill" 只需 TOOL_REGISTRY[name] = fn。
TOOL_REGISTRY 的 key 对应 agent frontmatter 的 tools 字段。
"""
from __future__ import annotations
from typing import Callable

import pandas as pd

from core.zg_indicators import calc_kdj, calc_macd

TOOL_REGISTRY: dict[str, Callable] = {}

# 工具 schema（OpenAI function-calling 格式）
_SCHEMAS: dict[str, dict] = {}


def register(name: str, fn: Callable, description: str, parameters: dict) -> None:
    """注册一个工具。

    Args:
        name: 工具名（对应 agent frontmatter 的 tools 列表项）。
        fn: 可调用对象。
        description: 工具描述（给 LLM 看的）。
        parameters: JSON Schema 格式的参数定义。
    """
    TOOL_REGISTRY[name] = fn
    _SCHEMAS[name] = {
        "type": "function",
        "function": {
            "name": name,
            "description": description,
            "parameters": {
                "type": "object",
                "properties": parameters,
                "required": list(parameters.keys()),
            },
        },
    }


def get_schemas(names: list[str]) -> list[dict]:
    """取指定工具的 OpenAI function schema 列表。"""
    return [_SCHEMAS[n] for n in names if n in _SCHEMAS]


# ── 预注册 data_fetcher 工具 ──────────────────────────────────

try:
    from . import data_fetcher

    register(
        "get_price",
        data_fetcher.get_price,
        "获取 A 股最新价、PE、PB",
        {"code": {"type": "string", "description": "6 位股票代码，如 000001"}},
    )
    register(
        "get_kline",
        lambda code, days=300: data_fetcher.get_kline(code, days),
        "获取日 K 线数据，含 date/open/high/low/close/volume",
        {
            "code": {"type": "string", "description": "6 位股票代码"},
            "days": {"type": "integer", "description": "天数，默认 300"},
        },
    )
    register(
        "get_fundamentals",
        data_fetcher.get_fundamentals,
        "获取关键财务指标（ROE/净利率/负债率等）",
        {"code": {"type": "string", "description": "6 位股票代码"}},
    )
    register(
        "get_news",
        lambda keyword, limit=20: data_fetcher.get_news(keyword, limit),
        "获取相关新闻",
        {
            "keyword": {"type": "string", "description": "搜索关键词"},
            "limit": {"type": "integer", "description": "返回条数，默认 20"},
        },
    )
except ImportError:
    pass


# ── 技术指标工具（T2-1 验证用）────────────────────────────────

def calc_indicators(kline: list[dict]) -> dict:
    """输入按时间升序的同周期 K 线，返回研究指标序列的末值。"""
    if len(kline) < 26:
        return {"error": f"K 线数据不足（需要≥26条，当前{len(kline)}条）"}

    bars = pd.DataFrame(kline)
    closes = bars["close"]
    macd = calc_macd(closes).iloc[-1]
    kdj = calc_kdj(bars["high"], bars["low"], closes).iloc[-1]
    return {
        "ma5": round(float(closes.tail(5).mean()), 2),
        "ma20": round(float(closes.tail(20).mean()), 2),
        "macd_dif": float(macd.DIF),
        "macd_dea": float(macd.DEA),
        "macd_bar": float(macd.MACD),
        "kdj_k": float(kdj.K),
        "kdj_d": float(kdj.D),
        "kdj_j": float(kdj.J),
        "latest_close": float(closes.iloc[-1]),
    }


register(
    "calc_indicators",
    calc_indicators,
    "输入按时间升序、同一周期和复权口径的 K 线，返回 MA5/20、MACD 的 DIF/DEA/双倍柱及 K/D/J。",
    {
        "kline": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "date": {"type": "string"},
                    "open": {"type": "number"},
                    "high": {"type": "number"},
                    "low": {"type": "number"},
                    "close": {"type": "number"},
                    "volume": {"type": "number"},
                },
            },
            "description": "K 线数据列表",
        },
    },
)
