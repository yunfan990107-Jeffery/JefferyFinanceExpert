"""Read-only live UI check of the approved allocation and tactical conditions."""
from pathlib import Path
import json
import sqlite3
import sys
from urllib.request import urlopen

from playwright.sync_api import expect,sync_playwright

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from core import long_term
OUT=ROOT/'投资管理与规划/界面验证/恒科纳入-2026-11-13'


def balances():
    with sqlite3.connect(long_term.DB) as db:
        return {name:db.execute('SELECT * FROM '+name+' ORDER BY rowid').fetchall() for name in
                ('snapshots','strategy_valuations','asset_valuations','fund_account_valuations',
                 'cashflows','manager_plans','manager_fills','settings')}


def main():
    OUT.mkdir(parents=True,exist_ok=True)
    before=balances()
    with sync_playwright() as p:
        browser=p.chromium.launch(headless=True)
        try:
            for port in (3000,3081):
                url=f'http://127.0.0.1:{port}'
                data=json.load(urlopen(url+'/api/long-term',timeout=20))
                weights={a['id']:a['target'] for a in data['assets']}
                assert sum(weights.values())==100 and weights['cash']==15 and weights['hstech']==5
                page=browser.new_page(viewport={'width':1440,'height':1000})
                errors=[];page.on('pageerror',lambda e:errors.append(str(e)))
                page.goto(url+'/?invest=overview');page.wait_for_load_state('networkidle')
                card=page.get_by_role('region',name='恒科战术资金池')
                expect(card).to_be_visible()
                expect(card.get_by_text('目标 5% · 由核心货基 20% 调整至 15%')).to_be_visible()
                expect(card.get_by_text('PE ≤ 22',exact=True)).to_be_visible()
                expect(card.get_by_text('PE ≥ 25',exact=True)).to_be_visible()
                budget=page.get_by_role('region',name='下一笔资金分配')
                expect(budget.get_by_text('恒生科技 · 估值战术池',exact=True)).to_be_visible()
                expect(budget.get_by_text('¥1,416.77',exact=True)).to_be_visible()
                card.screenshot(path=str(OUT/f'恒科策略卡-{port}.png'))
                page.screenshot(path=str(OUT/f'总览-桌面-{port}.png'),full_page=True)
                for width in (1024,768,390):
                    page.set_viewport_size({'width':width,'height':844})
                    assert page.evaluate('document.documentElement.scrollWidth<=innerWidth'),(port,width)
                page.screenshot(path=str(OUT/f'总览-手机-{port}.png'),full_page=True)
                page.get_by_role('button',name='策略研究',exact=True).click()
                current=page.get_by_role('region',name='当前恒科方案历史模拟')
                expect(current).to_be_visible()
                expect(current.get_by_text('15.16%',exact=True)).to_be_visible()
                expect(current.get_by_role('img',name='当前恒科方案历史净值曲线')).to_be_visible()
                assert not errors,errors
                page.close()
                print('PASS',port,'targets, conditional salary budget, valuation card, research and responsive widths')
        finally:
            browser.close()
    assert before==balances(),'Actual ledger changed during browser checks'
    print('PASS actual holdings, snapshots, flows, executions and settings unchanged')


if __name__=='__main__':main()
