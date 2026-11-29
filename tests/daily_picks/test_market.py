from datetime import date, datetime, timedelta

from core.daily_picks.models import DailyReport
from core.daily_picks.store import PickStore
from core.daily_picks.market import refresh
from .test_ledger import sample, NOW


class Provider:
    def __init__(self):
        self.calls = []

    def calendar(self, start, end):
        return {(start+timedelta(days=i)).isoformat(): (start+timedelta(days=i)).weekday() < 5
                for i in range((end-start).days+1)}

    def history(self, code, kind, start, end):
        self.calls.append((code,kind,start,end))
        return [dict(day=d,open=10,close=11,adj_factor=1)
                for d,opened in self.calendar(start,end).items() if opened]


def test_no_picks_requires_no_credentials_or_network(tmp_path):
    assert refresh(PickStore(tmp_path/'p.sqlite'))['status'] == 'empty'


def test_refresh_caches_prices_by_code_and_reuses_overlapping_reports(tmp_path):
    store = PickStore(tmp_path/'p.sqlite')
    first = store.publish(DailyReport.model_validate(sample()),now=NOW)
    store.publish(DailyReport.model_validate(sample(market_summary='修订')),now=NOW)
    provider = Provider()
    status = refresh(store, provider=provider, now=NOW+timedelta(days=1))
    assert status['status'] == 'complete'
    assert len(provider.calls) == 1
    assert provider.calls[0][2] == date(2026,11,9)
    result = store.performance(first['candidates'][0]['id'])
    assert result['next_open']['baseline_price'] == 10


def test_incomplete_calendar_is_recorded_as_failure(tmp_path):
    store = PickStore(tmp_path/'p.sqlite')
    store.publish(DailyReport.model_validate(sample()),now=NOW)
    provider = Provider()
    provider.calendar = lambda *_: {}
    assert refresh(store,provider=provider,now=NOW)['status'] == 'failed'
    assert store.state()['status'] == 'failed'
