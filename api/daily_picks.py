"""Read-only recommendation API; browsing never starts models or network sync."""
from functools import lru_cache
from datetime import date
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query

from core.daily_picks.store import PickStore

router = APIRouter(prefix='/api/daily-picks', tags=['daily-picks'])


@lru_cache
def get_store():
    return PickStore()


@router.get('/latest')
def latest(store=Depends(get_store)):
    return {'data':store.latest()}


@router.get('/history')
def history(limit: int = Query(60, ge=1, le=1000), offset: int = Query(0,ge=0), store=Depends(get_store)):
    return {'data':store.history(limit,offset)}


@router.get('/status')
def sync_status(store=Depends(get_store)):
    return {'data':store.state()}


@router.get('/records')
def records(q: str = Query('',max_length=80), start: date | None = None, end: date | None = None,
            asset_type: Literal['stock','etf'] | None = None, status: Literal['complete','blocked'] | None = None,
            limit: int = Query(30,ge=1,le=100), offset: int = Query(0,ge=0), store=Depends(get_store)):
    if start and end and start>end:
        raise HTTPException(422,'起始日期不能晚于结束日期')
    return {'data':store.records(q,start,end,asset_type,status,limit,offset)}


@router.get('/reports/{key}')
def report(key: str, store=Depends(get_store)):
    try:
        return {'data':store.report(key)}
    except KeyError as error:
        raise HTTPException(404,'推荐批次不存在') from error


@router.get('/reports/{key}/versions')
def versions(key: str, store=Depends(get_store)):
    try:
        return {'data':store.versions(key)}
    except KeyError as error:
        raise HTTPException(404,'推荐批次不存在') from error


@router.get('/recommendations/{key}/performance')
def performance(key: str, store=Depends(get_store)):
    try:
        return {'data':store.performance(key)}
    except KeyError as error:
        raise HTTPException(404,'推荐记录不存在') from error
