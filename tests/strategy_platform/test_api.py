from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest


@pytest.fixture
def client(tmp_path):
    from api.strategy_platform import router, get_platform
    from core.strategy_platform.service import PlatformService
    from core.quant.config import QuantSettings
    service = PlatformService(tmp_path/'platform', QuantSettings(tmp_path/'missing.duckdb',tmp_path/'runs'),launch=False)
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_platform] = lambda:service
    return TestClient(app)


def test_list_and_detail_use_one_registry(client):
    response = client.get('/api/strategy-platform/strategies')
    assert response.status_code == 200
    first = response.json()['data'][0]
    assert client.get('/api/strategy-platform/strategies/'+first['id']).json()['data'] == first


def test_unknown_strategy_and_extra_execution_params_rejected(client):
    response = client.post('/api/strategy-platform/jobs',json=dict(kind='screen',strategy_ids=['missing'],start='2026-01-02',end='2026-01-02'))
    assert response.status_code == 404
    response = client.post('/api/strategy-platform/jobs',json=dict(kind='screen',strategy_ids=['strategy-one-d23'],start='2026-01-02',end='2026-01-02',strategy_path='.env'))
    assert response.status_code == 422


def test_job_lifecycle_is_explicit_and_no_fake_results(client):
    response = client.post('/api/strategy-platform/jobs',json=dict(kind='screen',strategy_ids=['strategy-one-d23'],start='2026-01-02',end='2026-01-02'))
    assert response.status_code == 202
    key = response.json()['data']['run_id']
    assert client.get('/api/strategy-platform/jobs/'+key).json()['data']['status'] == 'queued'
    assert client.get('/api/strategy-platform/jobs/'+key+'/result').status_code == 409


def test_frozen_fork_is_blocked_and_template_fork_works(client):
    base = '/api/strategy-platform/strategies'
    assert client.post(base+'/strategy-one-d23/experiments',json={'name':'x','spec':{}}).status_code == 422
    spec = client.get(base+'/double-five-template').json()['data']['spec']
    child = client.post(base+'/double-five-template/experiments',json={'name':'test','spec':spec})
    assert child.status_code == 201
    assert child.json()['data']['status'] == 'experiment'


def test_main_mounts_platform_without_removing_legacy_routes():
    from api.main import app
    paths = app.openapi()['paths']
    assert '/api/strategy-platform/strategies' in paths
    assert '/api/screen' in paths
    assert '/api/quant/backtests' in paths


def test_chart_rejects_unknown_job_without_reading_market_database(client):
    assert client.get('/api/strategy-platform/jobs/'+('a'*32)+'/chart/600000.SH').status_code == 404
