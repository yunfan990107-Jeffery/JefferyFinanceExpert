"""Dashboard cache endpoints; viewing never starts data gathering or research."""
from fastapi import APIRouter, Depends, Query

from core.dashboard import DB, read_cached_news, read_indices, read_kline

router = APIRouter(prefix="/api/dashboard", tags=["dashboard"])


def get_database():
    return DB


@router.get("/news")
def news(limit: int = Query(10, ge=1, le=100), database=Depends(get_database)):
    return {"data": read_cached_news(database, limit)}


@router.get("/indices")
def indices(database=Depends(get_database)):
    return {"data": read_indices(database)}


@router.get("/kline/{code}")
def kline(code: str, days: int = Query(250, ge=1, le=1000), database=Depends(get_database)):
    return {"data": read_kline(database, code, days)}
