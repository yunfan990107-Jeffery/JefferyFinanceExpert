"""JSON / Markdown 报告生成。

报告首页必须展示四项限制声明（设计书 §10）：
1. 幸存者偏差：当前上市股票池；
2. 历史 ST 为名称近似；
3. 日线保守成交模型；
4. 费用参数与样本期。
"""
from __future__ import annotations

import json
from typing import Any, Mapping

_LIMITATIONS = [
    {
        "id": "survivorship_bias",
        "title": "幸存者偏差",
        "statement": "股票池为当前正常上市、当前非 ST 的沪深主板 A 股，已退市股票不进入样本，历史表现可能被高估。",
    },
    {
        "id": "historical_st_approx",
        "title": "历史 ST 为名称近似",
        "statement": "官方逐日 ST 列表无权限，历史 ST 状态由 namechange 名称区间近似，不等价于官方列表。",
    },
    {
        "id": "daily_bar_fill_model",
        "title": "日线保守成交模型",
        "statement": "信号在 t 日收盘生成、t+1 开盘撮合；日线无法还原涨跌停队列与盘中顺序，采用保守 next-open 模型。",
    },
    {
        "id": "cost_parameters",
        "title": "费用参数",
        "statement": "费用与滑点为模拟值，每次运行完整记录实际采用值，不构成真实交易成本。",
    },
]


def build_report(
    *,
    run_id: str,
    strategy_id: str,
    strategy_hash: str,
    data_version: str,
    engine_version: str,
    seed: int,
    cost_model: Mapping[str, Any],
    metrics: Mapping[str, float],
    reject_reasons: Mapping[str, int],
    sample_start: str,
    sample_end: str,
    fill_at: str = "next_open",
) -> dict[str, Any]:
    """组装结构化报告字典。"""
    return {
        "run_id": run_id,
        "strategy": {
            "strategy_id": strategy_id,
            "strategy_hash": strategy_hash,
        },
        "environment": {
            "data_version": data_version,
            "engine_version": engine_version,
            "seed": seed,
            "cost_model": dict(cost_model),
            "sample_start": sample_start,
            "sample_end": sample_end,
        },
        "metrics": {k: _json_safe(v) for k, v in metrics.items()},
        "reject_reasons": dict(reject_reasons),
        "limitations": _limitations_for(fill_at),
    }


def _limitations_for(fill_at: str) -> list[dict[str, str]]:
    limitations = [dict(item) for item in _LIMITATIONS]
    fill_item = next(
        item for item in limitations if item["id"] == "daily_bar_fill_model"
    )
    if fill_at == "same_close":
        fill_item["statement"] = (
            "信号在 t 日收盘确认并按当日收盘价模拟成交；日线无法还原尾盘盘口、"
            "涨跌停队列与实际冲击成本，该口径可能高估可成交性。"
        )
    return limitations


def _json_safe(value: Any) -> Any:
    import math

    if isinstance(value, float):
        if math.isnan(value):
            return None
        if math.isinf(value):
            return "inf" if value > 0 else "-inf"
    return value


def to_json(report: dict[str, Any]) -> str:
    return json.dumps(report, ensure_ascii=False, indent=2)


def to_markdown(report: dict[str, Any]) -> str:
    """生成含限制声明的 Markdown 报告。"""
    lines: list[str] = []
    lines.append(f"# 回测报告 {report['run_id']}")
    lines.append("")
    lines.append(f"- 策略：{report['strategy']['strategy_id']}")
    lines.append(f"- 策略哈希：{report['strategy']['strategy_hash']}")
    lines.append(f"- 数据版本：{report['environment']['data_version']}")
    lines.append(f"- 引擎版本：{report['environment']['engine_version']}")
    lines.append(f"- 样本期：{report['environment']['sample_start']} 至 {report['environment']['sample_end']}")
    lines.append("")

    lines.append("## 指标")
    lines.append("")
    lines.append("| 指标 | 值 |")
    lines.append("|---|---|")
    for key, value in report["metrics"].items():
        lines.append(f"| {key} | {value} |")
    lines.append("")

    if report["reject_reasons"]:
        lines.append("## 拒单统计")
        lines.append("")
        lines.append("| 原因 | 次数 |")
        lines.append("|---|---|")
        for reason, count in report["reject_reasons"].items():
            lines.append(f"| {reason} | {count} |")
        lines.append("")

    lines.append("## 限制声明")
    lines.append("")
    for limitation in report["limitations"]:
        lines.append(f"- **{limitation['title']}**：{limitation['statement']}")
    lines.append("")

    return "\n".join(lines)
