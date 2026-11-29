"""JSON / Markdown 报告生成。

报告首页必须展示历史股票池、ST 近似、日线成交、费用容量和公司行动范围。
"""
from __future__ import annotations

import json
from typing import Any, Mapping

_LIMITATIONS = [
    {
        "id": "historical_universe",
        "title": "历史股票池",
        "statement": "股票池按上市日、退市日动态还原沪深主板；证券主数据缺失或分类错误仍可能影响历史覆盖。",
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
        "statement": "费用、滑点和成交量参与率为模拟值，每次运行完整记录实际参数，不等于真实冲击成本。",
    },
    {
        "id": "corporate_action_scope",
        "title": "公司行动范围",
        "statement": "账户处理已实施现金分红与送转股；配股、合并、要约等其他公司行动尚未建模，现金税务字段缺失时采用可追踪近似。",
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
    entry_fill_at: str | None = None,
    exit_fill_at: str | None = None,
) -> dict[str, Any]:
    """组装结构化报告字典。"""
    effective_entry_fill_at = entry_fill_at or fill_at
    effective_exit_fill_at = exit_fill_at or fill_at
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
            "execution": {
                "signal_at": "close",
                "fill_at": fill_at,
                "entry_fill_at": effective_entry_fill_at,
                "exit_fill_at": effective_exit_fill_at,
                "transaction_price_basis": "raw",
                "valuation_price_basis": "raw_close",
                "indicator_price_basis": "point_in_time_continuous",
                "corporate_actions": "implemented_dividend_and_stock_bonus",
            },
        },
        "metrics": {k: _json_safe(v) for k, v in metrics.items()},
        "reject_reasons": dict(reject_reasons),
        "limitations": _limitations_for(
            fill_at,
            effective_entry_fill_at,
            effective_exit_fill_at,
        ),
    }


def _limitations_for(
    fill_at: str,
    entry_fill_at: str | None = None,
    exit_fill_at: str | None = None,
) -> list[dict[str, str]]:
    limitations = [dict(item) for item in _LIMITATIONS]
    effective_entry_fill_at = entry_fill_at or fill_at
    effective_exit_fill_at = exit_fill_at or fill_at
    fill_item = next(
        item for item in limitations if item["id"] == "daily_bar_fill_model"
    )
    if effective_entry_fill_at == "same_close" and effective_exit_fill_at == "same_close":
        fill_item["statement"] = (
            "信号在 t 日收盘确认并按当日收盘价模拟成交；日线无法还原尾盘盘口、"
            "涨跌停队列与实际冲击成本，该口径可能高估可成交性。"
        )
    elif effective_entry_fill_at.startswith("same_close"):
        fill_item["statement"] = (
            "入场信号在 t 日收盘确认并按当日收盘价模拟成交，退出在后续交易日开盘撮合；"
            "日线无法还原尾盘盘口、涨跌停队列与实际冲击成本。"
        )
        limitations.append(
            {
                "id": "same_close_entry_model",
                "title": "同收盘入场为乐观研究假设",
                "statement": (
                    "完整日线涨幅、成交量和技术指标在收盘后才最终确认，同一收盘价入场"
                    "可能高估可成交性；结果不可视为无前视的实盘收益。"
                ),
            }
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
