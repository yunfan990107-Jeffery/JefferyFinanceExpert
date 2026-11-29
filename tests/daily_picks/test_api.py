from fastapi import FastAPI
from fastapi.testclient import TestClient


def test_read_only_routes_handle_empty_and_unknown_records(tmp_path):
    from api.daily_picks import get_store, router
    from core.daily_picks.store import PickStore
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_store] = lambda: PickStore(tmp_path/'picks.sqlite')
    with TestClient(app) as client:
        assert client.get('/api/daily-picks/latest').json() == {'data': None}
        assert client.get('/api/daily-picks/history').json()['data'] == []
        assert client.get('/api/daily-picks/reports/missing').status_code == 404
        assert client.get('/api/daily-picks/recommendations/missing/performance').status_code == 404
        assert client.post('/api/daily-picks/latest', json={}).status_code == 405


def test_published_snapshot_and_curves_are_exposed_without_research_calls(tmp_path):
    from api.daily_picks import get_store,router
    from core.daily_picks.models import DailyReport
    from core.daily_picks.store import PickStore
    from .test_ledger import sample,NOW
    store = PickStore(tmp_path/'picks.sqlite')
    report = store.publish(DailyReport.model_validate(sample()),now=NOW)
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_store] = lambda:store
    with TestClient(app) as client:
        assert client.get('/api/daily-picks/latest').json()['data']['id'] == report['id']
        assert client.get(f"/api/daily-picks/reports/{report['id']}").json()['data'] == report
        key = report['candidates'][0]['id']
        observed = client.get(f'/api/daily-picks/recommendations/{key}/performance')
        assert observed.status_code == 200
        assert observed.json()['data']['trigger_status'] == '未核验触发'
        assert client.get('/api/daily-picks/history?offset=1').json()['data'] == []
