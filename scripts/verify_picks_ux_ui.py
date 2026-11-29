"""Real empty-state plus isolated UX/chart fixture. Never publishes sample recommendations."""
from copy import deepcopy
from datetime import date,timedelta
import json
import math
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from urllib.parse import urlparse,parse_qs
from urllib.request import urlopen

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
import pandas as pd
from playwright.sync_api import expect,sync_playwright
from scripts.verify_daily_picks_ui import fixture,record_count
from core.research_zg import build_zg_bundle,prepare_zg_frame

OUT=ROOT/'output/picks-ux-verification/2026-11-15'


def chart_fixture(code):
    dates=[date(2026,1,1)+timedelta(days=i) for i in range(317)]
    dates=[day for day in dates if day.weekday()<5][-200:]
    rows=[]
    for i,day in enumerate(dates):
        close=10+i*.015+math.sin(i/7)*.5
        rows.append(dict(date=str(day),open=close-.06,high=close+.18,low=close-.2,close=close,volume=10000+i*20))
    frame=prepare_zg_frame(pd.DataFrame(rows))
    return dict(status='available',ts_code=code,asset_type='stock',kline=rows,
                chart=build_zg_bundle(code,frame)['chart'],as_of=rows[-1]['date'],source='隔离界面测试行情（非真实行情）',
                adjustment_label='未复权原始价格',volume_unit='手',stale=False,
                warnings=['界面测试样本，非真实推荐或投资建议。','当前走势，非当时截图。'])


def main():
    OUT.mkdir(parents=True,exist_ok=True)
    url=os.environ.get('DAILY_PICKS_UI_URL','http://127.0.0.1:3000')
    before=record_count()
    with urlopen(url+'/api/daily-picks/latest',timeout=15) as response:
        real=json.load(response)['data']
    metrics={}
    with TemporaryDirectory() as folder,sync_playwright() as pw:
        report,performance=fixture(folder)
        original=report['candidates'][0]
        original['name']='股票样本A（测试）'
        for name,code,kind in [('股票样本B（测试）','000001.SZ','stock'),('ETF样本（测试）','510300.SH','etf')]:
            pick=deepcopy(original);pick.update(name=name,ts_code=code,asset_type=kind,id=report['id']+'-'+code)
            report['candidates'].append(pick)
        graph=chart_fixture(original['ts_code'])
        browser=pw.chromium.launch(headless=True)
        page=browser.new_page(viewport=dict(width=1440,height=1000),device_scale_factor=1)
        errors=[];page.on('pageerror',lambda error:errors.append(str(error)))
        try:
            page.goto(url+'/?picks=today');page.wait_for_load_state('networkidle')
            expect(page.get_by_role('heading',name='每日推荐',exact=True)).to_be_visible()
            if real is None:expect(page.get_by_role('heading',name='首份正式研究尚未发布')).to_be_visible()
            page.screenshot(path=str(OUT/'真实空态-桌面.png'),full_page=True)
            page.get_by_role('tab',name='历史追踪').click()
            if real is None:expect(page.get_by_role('heading',name='暂无历史推荐')).to_be_visible()

            def route(request):
                parsed=urlparse(request.request.url);path=parsed.path;query=parse_qs(parsed.query)
                if path.endswith('/chart'):
                    code=path.split('/')[-2].split('-',1)[-1];result=dict(graph,ts_code=code)
                elif path.endswith('/performance'):result=performance
                elif path.endswith('/versions'):result=[report]
                elif path.endswith('/records'):
                    rows=[dict(id=p['id'],report_id=report['id'],report_date=report['report_date'],revision=1,status='complete',name=p['name'],ts_code=p['ts_code'],asset_type=p['asset_type'],performance=performance) for p in report['candidates']]
                    q=query.get('q',[''])[0]
                    if q:rows=[r for r in rows if q in r['name']+' '+r['ts_code']]
                    if query.get('asset_type'):rows=[r for r in rows if r['asset_type']==query['asset_type'][0]]
                    result=dict(items=rows,total=len(rows),has_more=False)
                elif path.endswith('/status'):result=dict(status='complete',checked_at='2026-11-13T20:40:00+08:00',expected_through='2026-11-13',errors=[])
                elif path.endswith('/history'):result=[report]
                else:result=report
                request.fulfill(json=dict(data=result))
            page.route('**/api/daily-picks/**',route)
            page.goto(url+'/?picks=today');page.wait_for_load_state('networkidle')
            expect(page.get_by_role('button',name='股票样本A（测试） 查看K线')).to_be_visible()
            assert page.locator('.picks-summary-card').count()==3
            metrics['desktop_actions']=page.get_by_role('button',name='看 K 线',exact=True).evaluate_all('(es)=>es.map(e=>e.getBoundingClientRect().y)')
            page.screenshot(path=str(OUT/'三候选摘要-桌面.png'),full_page=True)
            page.get_by_role('button',name='股票样本A（测试） 查看K线').click()
            expect(page.get_by_role('button',name='KDJ',exact=True)).to_have_attribute('aria-pressed','true')
            expect(page.get_by_role('img',name='K线、成交量与KDJ图表')).to_be_visible() if page.get_by_role('img',name='K线、成交量与KDJ图表').count() else None
            expect(page.get_by_role('img',name='短期砖型图',exact=False)).to_be_visible()
            assert page.locator('.picks-chart-detail canvas').count()>=3
            for label in ['K','D','J']:expect(page.locator('.picks-chart-detail').get_by_text(label,exact=True)).to_be_visible()
            detail_url=page.url
            page.get_by_role('button',name='MACD',exact=True).click()
            expect(page.get_by_role('button',name='MACD',exact=True)).to_have_attribute('aria-pressed','true')
            page.get_by_role('button',name='KDJ',exact=True).click()
            page.get_by_role('button',name='黄白线',exact=True).click()
            expect(page.get_by_role('button',name='黄白线',exact=True)).to_have_attribute('aria-pressed','true')
            page.screenshot(path=str(OUT/'K线-KDJ-量能-砖型图-桌面.png'),full_page=True)
            page.reload();expect(page.get_by_role('button',name='KDJ',exact=True)).to_be_visible()
            assert 'pick=' in page.url and 'report=' in page.url
            page.go_back();expect(page.get_by_role('button',name='股票样本A（测试） 查看K线')).to_be_visible()
            page.go_forward();expect(page.get_by_role('button',name='KDJ',exact=True)).to_be_visible()
            page.get_by_role('tab',name='后续表现',exact=True).click()
            expect(page.get_by_role('img',name='推荐后双口径涨跌曲线')).to_be_visible()
            page.get_by_role('button',name='近5日',exact=True).click()
            page.screenshot(path=str(OUT/'价格跟踪-桌面.png'),full_page=True)
            page.get_by_role('tab',name='历史追踪',exact=True).click()
            expect(page.get_by_role('table',name='历史推荐记录')).to_be_visible()
            page.get_by_label('搜索股票或代码').fill('510300')
            expect(page.get_by_role('button',name='查看 ETF样本（测试）')).to_be_enabled()
            expect(page.get_by_role('button',name='查看 股票样本A（测试）')).to_have_count(0)
            page.screenshot(path=str(OUT/'历史搜索-桌面.png'),full_page=True)
            page.get_by_role('button',name='查看 ETF样本（测试）').click()
            expect(page.get_by_role('button',name='KDJ',exact=True)).to_be_visible()
            page.get_by_role('button',name='返回历史记录',exact=True).click()
            expect(page.get_by_label('搜索股票或代码')).to_have_value('510300')
            page.get_by_role('button',name='清空筛选').click()
            page.get_by_role('tab',name='当日推荐',exact=True).click()
            for width in [1440,1024,768,390,375]:
                page.set_viewport_size(dict(width=width,height=900))
                assert page.evaluate('document.documentElement.scrollWidth <= innerWidth'),width
            metrics['mobile_first_action_y']=page.get_by_role('button',name='看 K 线',exact=True).first.bounding_box()['y']
            page.screenshot(path=str(OUT/'三候选摘要-手机.png'),full_page=True)
            mobile=page.get_by_role('navigation',name='常用导航');expect(mobile).to_be_visible()
            metrics['mobile_targets']=mobile.locator('button').evaluate_all('(es)=>es.map(e=>({label:e.textContent.trim(),h:e.getBoundingClientRect().height,w:e.getBoundingClientRect().width}))')
            mobile.get_by_role('button',name='更多',exact=True).click()
            expect(page.get_by_role('dialog',name='全部功能')).to_be_visible()
            page.keyboard.press('Escape');expect(page.get_by_role('dialog',name='全部功能')).to_have_count(0)
            page.get_by_role('button',name='股票样本A（测试） 查看K线').click()
            expect(page.get_by_role('button',name='KDJ',exact=True)).to_be_visible()
            assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
            assert page.locator('main').evaluate('(e)=>e.scrollWidth<=e.clientWidth'), 'main content must not hide internal overflow'
            assert page.locator('.picks-chart-detail').bounding_box()['width']<375, 'chart must resize to phone width'
            assert page.locator('.brick-chart svg').evaluate('(e)=>e.getBoundingClientRect().width<=e.parentElement.clientWidth+1'), 'brick chart must fit the same mobile range'
            page.screenshot(path=str(OUT/'K线指标-手机.png'),full_page=True)
            assert not errors,errors
            # Real homepage must never hit the previous model/write news endpoint.
            home=browser.new_page(viewport=dict(width=1440,height=1000));requests=[]
            home.on('request',lambda request:requests.append(request.url))
            home.goto(url+'/?page=dashboard');home.wait_for_load_state('networkidle')
            expect(home.get_by_role('heading',name='仪表盘',exact=True)).to_be_visible()
            assert not any(urlparse(u).path=='/api/news' for u in requests)
            home.screenshot(path=str(OUT/'真实首页只读-桌面.png'),full_page=True)
            metrics['dashboard_model_news_requests']=0
        finally:browser.close()
    assert record_count()==before
    metrics.update(status='passed',widths=[1440,1024,768,390,375],production_ledger_unchanged=True,real_reports=before)
    (OUT/'验证记录.json').write_text(json.dumps(metrics,ensure_ascii=False,indent=2),encoding='utf-8')
    print(json.dumps(metrics,ensure_ascii=False))


if __name__=='__main__':main()
