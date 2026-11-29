from datetime import date

import duckdb
import pandas as pd
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from .test_ledger import NOW, sample


def prices(code='000001.SZ', count=150):
    return pd.DataFrame([dict(ts_code=code, trade_date=d.date(), open=10+i*.01, high=11+i*.01,
                              low=9+i*.01, close=10.5+i*.01, vol=100+i, amount=1000+i)
                         for i,d in enumerate(pd.bdate_range(end='2026-11-13', periods=count))])


def local_db(path):
    with duckdb.connect(str(path)) as db:
        frame = pd.concat([prices(), prices('000001.SH')])
        db.execute('CREATE TABLE raw_daily AS SELECT * FROM frame')


def test_higher_period_chart_loads_exact_stock_from_local_history(tmp_path, monkeypatch):
    from core import data_fetcher
    from core.quant import config

    class FixedDate(date):
        @classmethod
        def today(cls):
            return cls(2026, 11, 15)

    database = tmp_path / "quant.duckdb"
    local_db(database)
    monkeypatch.setattr(config, "DEFAULT_DB_PATH", database)
    monkeypatch.setattr(data_fetcher, "date", FixedDate)
    monkeypatch.setattr(data_fetcher, "get_kline", lambda *args, **kwargs: pytest.fail("short cache"))
    rows = data_fetcher.get_long_stock_kline("000001", 365)
    assert len(rows) == 150
    assert rows[-1]["date"] == "2026-11-13"
    assert rows[-1]["volume"] == 249


def test_local_stock_uses_exchange_identity_and_canonical_brick_without_network(tmp_path):
    from core.daily_picks.chart import RecommendationChartStore
    path = tmp_path/'quant.duckdb'
    local_db(path)
    store = RecommendationChartStore(path, tmp_path/'cache', provider_factory=lambda: pytest.fail('network'),
                                      today=lambda: date(2026,11,15))
    result = store.chart(dict(ts_code='000001.SZ', asset_type='stock'), 120)
    assert result['status'] == 'available'
    assert len(result['kline']) == len(result['chart']['brick']) == 120
    assert result['kline'][-1]['volume'] == 249
    assert result['as_of'] == '2026-11-13'
    assert result['source'] == 'quant.duckdb/raw_daily'
    assert result['adjustment'] == 'unadjusted'
    assert result['stale'] is False
    assert any('除权' in warning for warning in result['warnings'])


def test_etf_bypasses_stock_table_fetches_fund_daily_and_caches(tmp_path):
    from core.daily_picks.chart import RecommendationChartStore
    calls = []
    class Provider:
        def history(self, code, kind, start, end):
            calls.append((code, kind, start, end))
            return prices(code)
    path = tmp_path/'quant.duckdb'
    local_db(path)
    store = RecommendationChartStore(path, tmp_path/'cache', provider_factory=Provider,
                                      today=lambda: date(2026,11,15))
    pick = dict(ts_code='510300.SH',asset_type='etf')
    result = store.chart(pick,120)
    assert result['status'] == 'available'
    assert result['source'] == 'Tushare/fund_daily'
    assert store.chart(pick,120)['kline'] == result['kline']
    assert len(calls) == 1
    assert calls[0][:2] == ('510300.SH','etf')


@pytest.mark.parametrize('count,expected', [(0,'unavailable'),(119,'insufficient')])
def test_missing_history_is_explicit_and_has_no_untrusted_brick(tmp_path,count,expected):
    from core.daily_picks.chart import RecommendationChartStore
    class Provider:
        def history(self,*args): return prices(count=count)
    store = RecommendationChartStore(tmp_path/'absent',tmp_path/'cache',provider_factory=Provider,
                                     today=lambda: date(2026,11,15))
    result = store.chart(dict(ts_code='000001.SZ',asset_type='stock'),250)
    assert result['status'] == expected
    assert result['chart'] is None
    assert result['message']


def test_wrong_identity_invalid_ohlc_and_provider_secrets_are_not_exposed(tmp_path):
    from core.daily_picks.chart import RecommendationChartStore
    class Provider:
        def history(self,*args): return prices('000001.SH')
    store = RecommendationChartStore(tmp_path/'absent', tmp_path/'cache',provider_factory=Provider)
    result = store.chart(dict(ts_code='000001.SZ',asset_type='stock'),120)
    assert result['status'] == 'unavailable'
    assert not result['kline']
    class Broken:
        def history(self,*args): raise RuntimeError('token=secret-user-token')
    store = RecommendationChartStore(tmp_path/'absent',tmp_path/'other',provider_factory=Broken)
    assert 'secret-user-token' not in str(store.chart(dict(ts_code='000001.SZ',asset_type='stock'),120))


@pytest.mark.parametrize('problem', ['missing_volume','inverted_high','duplicate_date','future_date','negative_volume'])
def test_incomplete_or_invalid_prices_are_never_drawn(tmp_path, problem):
    from core.daily_picks.chart import RecommendationChartStore
    frame = prices()
    if problem == 'missing_volume': frame = frame.drop(columns='vol')
    if problem == 'inverted_high': frame.loc[0,'high'] = 1
    if problem == 'duplicate_date': frame.loc[0,'trade_date'] = frame.loc[1,'trade_date']
    if problem == 'future_date': frame.loc[0,'trade_date'] = date(2026,11,16)
    if problem == 'negative_volume': frame.loc[0,'vol'] = -1
    class Provider:
        def history(self,*args): return frame
    store = RecommendationChartStore(tmp_path/'absent',tmp_path/'cache',provider_factory=Provider,
                                     today=lambda: date(2026,11,15))
    result = store.chart(dict(ts_code='000001.SZ',asset_type='stock'),120)
    assert result['status'] == 'unavailable'
    assert result['chart'] is None


def test_provider_has_bounded_request_and_uses_stock_vs_fund_endpoint(monkeypatch):
    from core.daily_picks.chart import OnDemandChartProvider
    import tushare
    observed = []
    class Client:
        def query(self, endpoint, **params):
            observed.append((endpoint,params))
            return pd.DataFrame()
    def client(token, timeout):
        assert token == 'test-only-token'
        assert timeout == 12
        return Client()
    monkeypatch.setenv('TUSHARE_TOKEN','test-only-token')
    monkeypatch.setattr(tushare,'pro_api',client)
    provider = OnDemandChartProvider()
    provider.history('000001.SZ','stock',date(2026,1,1),date(2026,11,15))
    provider.history('510300.SH','etf',date(2026,1,1),date(2026,11,15))
    assert [row[0] for row in observed] == ['daily','fund_daily']
    assert observed[0][1]['ts_code'] == '000001.SZ'
    assert observed[0][1]['start_date'] == '20260101'
    assert observed[0][1]['end_date'] == '20261115'


def test_stale_local_prices_survive_failed_refresh_with_visible_warning(tmp_path):
    from core.daily_picks.chart import RecommendationChartStore
    path = tmp_path/'quant.duckdb'
    local_db(path)
    class Broken:
        def history(self,*args): raise RuntimeError('not available')
    store = RecommendationChartStore(path,tmp_path/'cache',provider_factory=Broken,
                                     today=lambda: date(2026,12,1))
    result = store.chart(dict(ts_code='000001.SZ',asset_type='stock'),120)
    assert result['status'] == 'available'
    assert result['as_of'] == '2026-11-13'
    assert result['stale'] is True
    assert any('陈旧' in text for text in result['warnings'])


def test_chart_route_checks_recommendation_and_bounded_window_before_fetch(tmp_path):
    from api.daily_picks import get_store
    from api.daily_picks_charts import get_chart_store,router
    from core.daily_picks.models import DailyReport
    from core.daily_picks.store import PickStore
    store=PickStore(tmp_path/'picks.sqlite')
    report=store.publish(DailyReport.model_validate(sample()),now=NOW)
    key=report['candidates'][0]['id']
    observed=[]
    class Charts:
        def chart(self,pick,days):
            observed.append((pick['ts_code'],days))
            return dict(status='unavailable')
    app=FastAPI();app.include_router(router)
    app.dependency_overrides[get_store]=lambda:store
    app.dependency_overrides[get_chart_store]=Charts
    with TestClient(app) as client:
        assert client.get(f'/api/daily-picks/recommendations/{key}/chart').status_code == 200
        assert observed == [('600000.SH',250)]
        assert client.get(f'/api/daily-picks/recommendations/{key}/chart?days=119').status_code == 422
        assert client.get(f'/api/daily-picks/recommendations/{key}/chart?days=501').status_code == 422
        assert client.get(f"/api/daily-picks/recommendations/{report['id']}-000001.SZ/chart").status_code == 404
        assert client.get('/api/daily-picks/recommendations/000001.SZ/chart').status_code == 404
        assert len(observed) == 1
    assert store.report(report['id']) == report
    assert store.state()['status'] == 'not_started'
