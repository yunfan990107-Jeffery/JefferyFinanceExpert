"""Quant platform HTTP surface as an independent FastAPI Router.

Mount in any FastAPI app via ``app.include_router(router)``. This module
never imports ``api.main`` and never touches DuckDB directly — everything
goes through :class:`core.quant.service.QuantService`.
"""

from __future__ import annotations

import threading
from datetime import date
from pathlib import Path
from typing import Callable

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field, field_validator

from core.quant.errors import QuantError

router = APIRouter(prefix="/api/quant", tags=["quant"])

#: 进程内服务单例；测试通过 ``set_service`` 注入替身。
_service = None


def set_service(service) -> None:
    """替换服务单例（测试与集成用）。"""
    global _service
    _service = service


def get_service():
    global _service
    if _service is None:
        from core.quant.config import QuantSettings
        from core.quant.service import QuantService

        _service = QuantService(QuantSettings.from_env())
    return _service


def _launch_background(fn: Callable, *args) -> None:
    """进程内后台任务：POST 立即返回，计算在守护线程执行。"""
    threading.Thread(target=fn, args=args, daemon=True).start()


def _parse_yyyymmdd(value: str) -> date:
    try:
        return date.fromisoformat(f"{value[0:4]}-{value[4:6]}-{value[6:8]}")
    except (ValueError, IndexError) as error:
        raise ValueError(f"invalid date {value!r}: expected YYYYMMDD") from error


class BacktestRequest(BaseModel):
    strategy_path: str
    start: date
    end: date

    @field_validator("start", "end", mode="before")
    @classmethod
    def _coerce_date(cls, value):
        if isinstance(value, str) and "-" not in value:
            return _parse_yyyymmdd(value)
        return value


class OptimizationRequest(BaseModel):
    search_path: str
    start: date
    end: date

    @field_validator("start", "end", mode="before")
    @classmethod
    def _coerce_date(cls, value):
        if isinstance(value, str) and "-" not in value:
            return _parse_yyyymmdd(value)
        return value


@router.post("/backtests", status_code=202)
def submit_backtest(
    request: BacktestRequest,
    service=Depends(get_service),
) -> dict:
    strategy_path = Path(request.strategy_path)
    run_id = service.submit_backtest(strategy_path, request.start, request.end)
    _launch_background(
        service.execute_backtest, run_id, strategy_path, request.start, request.end
    )
    return {"run_id": run_id}


@router.get("/backtests/{run_id}")
def backtest_status(run_id: str, service=Depends(get_service)) -> dict:
    return dict(service.run_status(run_id))


@router.get("/backtests/{run_id}/report")
def backtest_report(run_id: str, service=Depends(get_service)) -> dict:
    try:
        return dict(service.run_report(run_id))
    except QuantError as error:
        raise HTTPException(status_code=404, detail=str(error)) from error


@router.post("/optimizations/stocks/{ts_code}", status_code=202)
def submit_optimization(
    ts_code: str,
    request: OptimizationRequest,
    service=Depends(get_service),
) -> dict:
    search_path = Path(request.search_path)
    run_id = service.submit_stock_optimization(
        ts_code, search_path, request.start, request.end
    )
    _launch_background(
        service.execute_stock_optimization,
        run_id,
        ts_code,
        search_path,
        request.start,
        request.end,
    )
    return {"run_id": run_id}


@router.get("/optimizations/{run_id}")
def optimization_status(run_id: str, service=Depends(get_service)) -> dict:
    return dict(service.run_status(run_id))


@router.get("/data/status")
def data_status(service=Depends(get_service)) -> dict:
    return dict(service.data_status())
