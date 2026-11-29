"""Headless visual QA against explicitly selected local test servers.

Usage: python scripts/verify_strategy_platform_ui.py --url http://127.0.0.1:3011
Does not submit calculations, place trades, or alter strategy versions.
"""
import argparse
import json
from pathlib import Path

from playwright.sync_api import sync_playwright


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('--url',default='http://127.0.0.1:3011')
    parser.add_argument('--job',default='2ff96a0b92ab4aa7a9fe6e9e0819871e')
    parser.add_argument('--backtest-job')
    parser.add_argument('--output',type=Path,default=Path('data/strategy_platform/ui-qa'))
    args=parser.parse_args()
    args.output.mkdir(parents=True,exist_ok=True)
    with sync_playwright() as p:
        browser=p.chromium.launch(headless=True)
        page=browser.new_page(viewport={'width':1440,'height':1080},device_scale_factor=1)
        errors=[]
        page.on('pageerror',lambda error:errors.append(str(error)))
        page.goto(args.url)
        page.wait_for_load_state('networkidle')
        page.locator('nav').get_by_text('系统概览',exact=True).click()
        page.get_by_text('策略一 · D23原版',exact=True).wait_for()
        page.locator('nav').get_by_text('策略选股',exact=True).click()
        page.get_by_role('option',name='策略一 · D23原版',exact=True).wait_for(state='attached')
        page.get_by_label('查看历史任务').select_option(args.job)
        page.locator('.platform-market').wait_for()
        page.screenshot(path=str(args.output/'screen.png'),full_page=True)
        cards=page.locator('.platform-signal-card')
        if cards.count():
            cards.first.click()
            page.get_by_role('dialog').wait_for()
            page.locator('.signal-modal canvas').first.wait_for(timeout=60000)
            page.screenshot(path=str(args.output/'detail.png'),full_page=True)
            page.get_by_role('button',name='关闭详情').click()
        page.locator('nav').get_by_text('策略回测',exact=True).click()
        page.get_by_text('冻结研究版本',exact=True).wait_for()
        assert page.get_by_text('+38.20%',exact=True).count()==0
        history=page.get_by_label('查看历史任务')
        if history.count() and args.backtest_job:
            history.select_option(args.backtest_job)
            page.get_by_role('img',name='策略表现曲线').wait_for()
        page.screenshot(path=str(args.output/'research.png'),full_page=True)
        page.locator('nav').get_by_text('单股对比',exact=True).click()
        page.get_by_role('button',name='运行策略对比').wait_for()
        page.screenshot(path=str(args.output/'compare.png'),full_page=True)
        page.set_viewport_size({'width':780,'height':1000})
        page.locator('nav').get_by_text('策略选股',exact=True).click()
        page.get_by_role('button',name='运行策略选股').wait_for()
        page.screenshot(path=str(args.output/'narrow.png'),full_page=True)
        assert not errors,errors
        browser.close()
        print(json.dumps({'status':'verified','screenshots':str(args.output),'page_errors':errors},ensure_ascii=True))


if __name__=='__main__':
    main()
