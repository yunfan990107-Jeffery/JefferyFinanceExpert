"""Recommendation-bound charts. Browsing never changes recommendation records."""
from functools import lru_cache
from fastapi import APIRouter, Depends, HTTPException, Query

from api.daily_picks import get_store
from core.daily_picks.chart import RecommendationChartStore

router = APIRouter(prefix='/api/daily-picks',tags=['daily-picks'])


@lru_cache
def get_chart_store():
    return RecommendationChartStore()


@router.get('/recommendations/{key}/chart')
def recommendation_chart(key: str, days: int = Query(250,ge=120,le=500),
                         store=Depends(get_store), charts=Depends(get_chart_store)):
    try:
        report = store.report(key.partition('-')[0])
        pick = next((p for p in report['candidates'] if p['id'] == key),None)
        if pick is None:
            raise KeyError(key)
    except KeyError as error:
        raise HTTPException(404,'推荐记录不存在') from error
    return {'data':charts.chart(pick,days)}
