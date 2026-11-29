"""Browser QA: real empty ledger + isolated intercepted sample, never fake live picks."""
import json
import os
import sqlite3
import sys
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.request import urlopen

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from core.daily_picks.models import DailyReport
from core.daily_picks.performance import HK
from core.daily_picks.store import PickStore, DEFAULT_DB
from playwright.sync_api import expect, sync_playwright

OUT = ROOT/'output/daily-picks-ui-verification'


def record_count():
    if not DEFAULT_DB.exists():
        return 0
    with sqlite3.connect(DEFAULT_DB) as db:
        return db.execute('SELECT COUNT(*) FROM reports').fetchone()[0]


def fixture(folder):
    store = PickStore(Path(folder)/'sample.sqlite')
    report = store.publish(DailyReport.model_validate(dict(
        schema_version=1, report_date='2026-11-09', market_as_of='2026-11-09',
        generated_at='2026-11-09T20:30:00+08:00', status='complete',
        market_summary='界面验证样本：所有标的及分析均为测试，不属于真实推荐。',limitations=[],candidates=[dict(
            ts_code='600000.SH',name='界面验证样本（非推荐）',asset_type='stock',strategy='测试策略',
            reference_date='2026-11-09',reference_close=10,reference_adj_factor=1,
            thesis='验证推荐理由与历史曲线的阅读体验；不包含投资建议。',
            technical='离线测试：趋势、成交量与均线证据。',fundamentals='离线测试：财务质量、估值及现金流摘要。',
            news_summary='离线测试：公告内容和披露时间。',entry_condition='测试条件未执行。',
            invalidation='示例失效条件。',exit_condition='示例退出依据。',risks=['测试数据不应写入正式推荐账本。'],
            sources=[dict(title='测试来源：上海证券交易所',url='https://www.sse.com.cn/',published_date='2026-11-09')])]
    )),now=datetime(2026,11,9,20,40,tzinfo=HK))
    days = ['2026-11-09','2026-11-10','2026-11-11','2026-11-12','2026-11-13']
    store.save_market('600000.SH',[dict(day=day,open=10+i*.2,close=close,adj_factor=1)
                                  for i,(day,close) in enumerate(zip(days,[10,10.4,10.1,10.8,10.6]))],dict.fromkeys(days,True))
    return report,store.performance(report['candidates'][0]['id'])


def main():
    from scripts.verify_picks_ux_ui import main as verify
    verify()


if __name__ == '__main__':
    main()
