"""Versioned strategy application API. No arbitrary client paths or code."""
from datetime import date
from functools import lru_cache
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from core.strategy_platform.service import PlatformService

router = APIRouter(prefix='/api/strategy-platform',tags=['strategy-platform'])


@lru_cache
def get_platform():
    return PlatformService()


def invoke(fn,*args):
    try:
        return {'data':fn(*args)}
    except KeyError as error:
        raise HTTPException(404,'策略版本或任务不存在') from error
    except ValueError as error:
        raise HTTPException(422,str(error)) from error


class ExperimentRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')
    name: str = Field(min_length=1,max_length=80)
    spec: dict


class JobRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')
    kind: Literal['screen','backtest','compare']
    strategy_ids: list[str] = Field(min_length=1,max_length=8)
    start: date
    end: date
    stock: str | None = None


@router.get('/strategies')
def strategies(app=Depends(get_platform)):
    return invoke(app.registry.list)


@router.get('/strategies/{key}')
def strategy(key:str,app=Depends(get_platform)):
    return invoke(app.registry.get,key)


@router.post('/strategies/{key}/experiments',status_code=201)
def experiment(key:str,request:ExperimentRequest,app=Depends(get_platform)):
    return invoke(app.registry.create_experiment,key,request.name,request.spec)


@router.post('/jobs',status_code=202)
def submit(request:JobRequest,app=Depends(get_platform)):
    return invoke(app.submit,request.kind,request.strategy_ids,request.start,request.end,request.stock)


@router.get('/jobs')
def jobs(app=Depends(get_platform)):
    return invoke(app.jobs)


@router.get('/jobs/{key}')
def status(key:str,app=Depends(get_platform)):
    return invoke(app.status,key)


@router.get('/jobs/{key}/result')
def result(key:str,app=Depends(get_platform)):
    try:
        return {'data':app.result(key)}
    except KeyError as error:
        raise HTTPException(404,'任务不存在') from error
    except ValueError as error:
        raise HTTPException(409,str(error)) from error


@router.get('/data-status')
def data_status(app=Depends(get_platform)):
    try:
        return {'data':app.data_status()}
    except Exception:
        return {'data':dict(status='unavailable',latest_date=None,message='本地量化数据库暂不可用；可能尚未建库或正在同步，请稍后重试')}


@router.get('/jobs/{key}/chart/{code}')
def chart(key:str,code:str,app=Depends(get_platform)):
    return invoke(app.chart,key,code)


@router.get('/paper')
def paper(app=Depends(get_platform)):
    return invoke(app.paper_status)


@router.get('/paper-holdings')
def paper_holdings():
    from core.paper_trading.account import FOLDER, PaperJournal, account_view
    try:
        return {'data': account_view(PaperJournal(FOLDER))}
    except (OSError, ValueError, KeyError) as error:
        raise HTTPException(503, '模拟账本暂不可读，未执行任何交易') from error


@router.get('/paper-holdings/log/{day}')
def paper_holdings_log(day:date):
    from core.paper_daily_log import daily_log
    from core.paper_trading.account import FOLDER, PaperJournal
    try:
        return {'data':daily_log(PaperJournal(FOLDER), day)}
    except KeyError as error:
        raise HTTPException(404, '该交易日尚无已结算日志') from error
    except (OSError, ValueError) as error:
        raise HTTPException(503, '模拟操作日志暂不可读') from error
