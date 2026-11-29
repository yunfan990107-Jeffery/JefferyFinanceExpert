from datetime import timedelta

from fastapi import FastAPI
from fastapi.testclient import TestClient

from core.daily_picks.models import DailyReport
from core.daily_picks.store import PickStore
from .test_ledger import sample,NOW


def test_records_searches_across_history_and_revisions_count_once(tmp_path):
    store=PickStore(tmp_path/'p.sqlite')
    first=store.publish(DailyReport.model_validate(sample()),now=NOW)
    revised=store.publish(DailyReport.model_validate(sample(market_summary='补充风险')),now=NOW)
    data=store.records(query='600000',limit=1)
    assert data['total']==1
    assert data['items'][0]['report_id']==revised['id']
    assert len(store.versions(first['id']))==2
    assert store.records(query='不存在')['total']==0
    assert store.records(query='测试股')['items'][0]['name']=='测试股票'


def test_records_filter_dates_asset_and_show_empty_decisions(tmp_path):
    store=PickStore(tmp_path/'p.sqlite')
    store.publish(DailyReport.model_validate(sample()),now=NOW)
    tomorrow=sample(report_date='2026-11-10',market_as_of='2026-11-10',
                    generated_at='2026-11-10T20:30:00+08:00',candidates=[],status='blocked',limitations=['数据不齐'])
    store.publish(DailyReport.model_validate(tomorrow),now=NOW+timedelta(days=1))
    assert store.records(asset_type='etf')['total']==0
    blocked=store.records(start='2026-11-10',end='2026-11-10',status='blocked')
    assert blocked['total']==1 and blocked['items'][0]['ts_code'] is None
    assert store.records(limit=1,offset=1)['items'][0]['ts_code']=='600000.SH'
    assert store.records(query='600000')['items'][0]['performance']['trigger_status']=='未核验触发'


def test_records_api_validates_filters_and_versions(tmp_path):
    from api.daily_picks import router,get_store
    store=PickStore(tmp_path/'p.sqlite')
    report=store.publish(DailyReport.model_validate(sample()),now=NOW)
    app=FastAPI();app.include_router(router);app.dependency_overrides[get_store]=lambda:store
    with TestClient(app) as client:
        assert client.get('/api/daily-picks/records?q=600000').json()['data']['total']==1
        assert client.get('/api/daily-picks/records?start=2026-11-10&end=2026-11-09').status_code==422
        assert client.get('/api/daily-picks/records?asset_type=typo').status_code==422
        assert client.get(f"/api/daily-picks/reports/{report['id']}/versions").status_code==200
        assert client.get('/api/daily-picks/reports/missing/versions').status_code==404
