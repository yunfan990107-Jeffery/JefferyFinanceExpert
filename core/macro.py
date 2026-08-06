"""Synchronous macro fact snapshot with a legacy text wrapper."""

from __future__ import annotations

import logging

logger = logging.getLogger(__name__)


def _latest(callable_, fields: tuple[str, ...]) -> dict:
    frame = callable_()
    if frame is None or frame.empty:
        return {}
    row = frame.iloc[-1]
    return {field: row.get(field) for field in fields if row.get(field) is not None}


def get_macro_snapshot() -> dict:
    result: dict = {}
    try:
        import akshare as ak

        result["cpi"] = _latest(ak.macro_china_cpi_monthly, ("date", "cpi_monthly"))
        result["pmi"] = _latest(ak.macro_china_pmi, ("月份", "制造业", "非制造业"))
        result["money_supply"] = _latest(
            ak.macro_china_money_supply, ("月份", "货币和准货币(M2)同比增长")
        )
    except Exception:
        logger.exception("Macro fact retrieval failed")
    return {key: value for key, value in result.items() if value}


def get_macro_context() -> str:
    snapshot = get_macro_snapshot()
    return "近期宏观环境：" + str(snapshot) if snapshot else ""
