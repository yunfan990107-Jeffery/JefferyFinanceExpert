"""Read-only live UI and ledger checks for weekly gold and eligible HSTECH."""
from pathlib import Path
import json,sys,sqlite3
import requests
from playwright.sync_api import sync_playwright,expect

ROOT=Path(__file__).resolve().parents[1];sys.path.insert(0,str(ROOT))
from core import long_term
OUT=ROOT/'投资管理与规划/界面验证/恒科提示与黄金周投-2026-11-24'


def ledger():
    with sqlite3.connect(long_term.DB) as db:
        return {name:db.execute('SELECT * FROM '+name+' ORDER BY rowid').fetchall()
            for (name,) in db.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")
            if name!='manager_signals'}


def main():
    OUT.mkdir(parents=True,exist_ok=True);before=ledger()
    data=requests.get('http://127.0.0.1:3000/api/long-term',timeout=20).json()
    assert data['policy']['gold_frequency']=='weekly' and data['policy']['hstech_frequency']=='weekly'
    schedule=data['manager']['scenario']['gold_schedule']
    assert round(sum(x['amount'] for x in schedule)*100)==round(data['manager']['scenario']['amounts']['gold']*100)
    with sync_playwright() as p:
        browser=p.chromium.launch(headless=True)
        page=browser.new_page(viewport={'width':1440,'height':1000});errors=[]
        page.on('pageerror',lambda e:errors.append(str(e)))
        page.goto('http://127.0.0.1:3000/?invest=overview');page.wait_for_load_state('networkidle')
        allocation=page.get_by_role('region',name='持仓与目标对照')
        manager=page.get_by_role('region',name='投资管家');performance=page.get_by_role('region',name='收益走势')
        expect(allocation).to_be_visible();expect(performance).to_be_visible()
        assert allocation.bounding_box()['y']+allocation.bounding_box()['height']<=manager.bounding_box()['y']
        assert manager.bounding_box()['y']+manager.bounding_box()['height']<=performance.bounding_box()['y']
        assert abs(allocation.bounding_box()['width']-performance.bounding_box()['width'])<2
        expect(page.get_by_text('周定投',exact=True)).to_be_visible()
        expect(page.get_by_text('月定投',exact=True)).to_be_visible()
        expect(page.get_by_text('条件买入',exact=True)).to_be_visible()
        expect(page.get_by_role('table',name='周定投日期与金额')).to_be_visible()
        assert page.get_by_text('买点已满足 · 到账后复核',exact=True).count()==0
        for asset in ['gold','hstech']:
            rows=data['manager']['scenario']['weekly_schedules'][asset]
            assert round(sum(x['amount'] for x in rows)*100)==round(data['manager']['scenario']['amounts'][asset]*100)
        if data['manager']['hstech']['action']=='buy':
            expect(page.get_by_text('符合条件，可以按周买入',exact=False)).to_be_visible()
            assert page.locator('.lt-funding-conditional').get_by_text('恒生科技 · 估值战术池',exact=True).count()==0
            expect(page.locator('.lt-funding-weekly').get_by_text('恒生科技 · 估值战术池',exact=True)).to_be_visible()
        if not data['snapshots']:expect(performance.get_by_text('收益曲线待积累',exact=True)).to_be_visible()
        page.screenshot(path=str(OUT/'桌面.png'),full_page=True)
        for width in [1024,768,390]:
            page.set_viewport_size({'width':width,'height':900})
            assert page.evaluate('document.documentElement.scrollWidth <= innerWidth'),width
        page.screenshot(path=str(OUT/'手机.png'),full_page=True)
        assert not errors,errors
        browser.close()
    assert before==ledger(),'Financial ledger changed during read-only verification'
    result=dict(passed=True,layout='allocation then manager then performance at bottom',
        weekly_dates=schedule,hstech=data['manager']['hstech']['action'],
        financial_ledger_unchanged=True,page_errors=errors,mobile_no_overflow=True)
    (OUT/'verification.json').write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf-8')
    print(json.dumps(result,ensure_ascii=False,indent=2))


if __name__=='__main__':main()
