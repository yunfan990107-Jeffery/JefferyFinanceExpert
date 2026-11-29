from datetime import datetime, timezone, timedelta

import pytest

from core.daily_picks.models import DailyReport
from core.daily_picks.store import PickStore

NOW = datetime(2026, 11, 9, 20, 31, tzinfo=timezone(timedelta(hours=8)))


def sample(**updates):
    value = dict(schema_version=1, report_date='2026-11-09', market_as_of='2026-11-09',
                 generated_at='2026-11-09T20:30:00+08:00', status='complete',
                 market_summary='观察市场环境', limitations=[], candidates=[dict(
                     ts_code='600000.SH', name='测试股票', asset_type='stock', strategy='测试策略',
                     reference_date='2026-11-09', reference_close=10,
                     thesis='仅用于离线测试', technical='技术证据', fundamentals='基本面证据',
                     news_summary='公告证据', entry_condition='等待条件', invalidation='失效条件',
                     exit_condition='退出依据', risks=['测试风险'],
                     sources=[dict(title='公告', url='https://www.sse.com.cn/')])])
    value.update(updates)
    return value


def test_publication_is_idempotent_and_revisions_preserve_original(tmp_path):
    store = PickStore(tmp_path/'picks.sqlite')
    original = store.publish(DailyReport.model_validate(sample()), now=NOW)
    assert store.publish(DailyReport.model_validate(sample()), now=NOW)['id'] == original['id']
    changed = store.publish(DailyReport.model_validate(sample(market_summary='补充风险')), now=NOW)
    assert changed['revision'] == 2
    assert store.report(original['id'])['market_summary'] == '观察市场环境'
    assert len(store.history()) == 2
    assert store.latest()['id'] == changed['id']


def test_invalid_future_or_duplicate_recommendations_are_rejected(tmp_path):
    store = PickStore(tmp_path/'picks.sqlite')
    with pytest.raises(ValueError):
        store.publish(DailyReport.model_validate(sample(generated_at='2026-11-10T20:30:00+08:00')), now=NOW)
    with pytest.raises(ValueError):
        DailyReport.model_validate(sample(candidates=sample()['candidates'] * 2))
    bad = sample()
    bad['candidates'][0]['reference_date'] = '2026-11-10'
    with pytest.raises(ValueError):
        DailyReport.model_validate(bad)


def test_zero_picks_and_blocked_reports_are_visible(tmp_path):
    store = PickStore(tmp_path/'picks.sqlite')
    assert store.latest() is None
    saved = store.publish(DailyReport.model_validate(sample(status='blocked', candidates=[],
                         limitations=['行情未更新'])), now=NOW)
    assert saved['candidates'] == []
    assert store.history()[0]['status'] == 'blocked'


def test_real_publication_time_not_generated_time_controls_tracking(tmp_path):
    store = PickStore(tmp_path/'picks.sqlite')
    saved = store.publish(DailyReport.model_validate(sample()), now=NOW + timedelta(days=1))
    assert saved['published_at'].startswith('2026-11-10')
    assert saved['candidates'][0]['published_at'] == saved['published_at']
