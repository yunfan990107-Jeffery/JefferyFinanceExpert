"""Read-only browser smoke test against the running workbench and real ledger."""
import os

from playwright.sync_api import expect, sync_playwright


def main():
    url = os.environ.get('PAPER_UI_TEST_URL', 'http://127.0.0.1:3000')
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        try:
            page = browser.new_page(viewport={'width': 1440, 'height': 900})
            errors = []
            page.on('pageerror', lambda error: errors.append(str(error)))
            page.goto(url)
            page.wait_for_load_state('networkidle')
            expect(page.get_by_role('heading', name='仪表盘')).to_be_visible()
            page.get_by_role('main').get_by_role('button', name='模拟持仓').click()
            expect(page.get_by_role('heading', name='模拟持仓', exact=True)).to_be_visible()
            expect(page.get_by_role('region', name='账户概览')).to_be_visible(timeout=12000)
            expect(page.get_by_text('策略一 · D23 原版 · 不发送实盘订单')).to_be_visible()
            log = page.get_by_role('region', name='每日操作日志')
            expect(log).to_be_visible()
            response = page.request.get(f'{url}/api/strategy-platform/paper-holdings')
            assert response.ok, response.status
            data = response.json()['data']
            assert data['initial_cash'] == 100000 and not data['live_orders']
            dates = {row['day'] for row in data['curve']}
            if '2026-11-09' in dates:
                path = '/api/strategy-platform/paper-holdings/log/2026-11-09'
                historical = page.request.get(url + path)
                assert historical.ok, (historical.url, historical.status, historical.text())
                assert historical.json()['data']['decision'] == 'market_blocked'
                if data['latest_session'] != '2026-11-09':
                    log.get_by_label('日志日期').select_option('2026-11-09')
                expect(log.get_by_text('大盘开仓条件未通过，未生成新买单。')).to_be_visible()
                expect(log.get_by_text('原始信号 336 只 · 现金流与估值通过 19 只 · 最终合格 0 只')).to_be_visible()
                expect(log.get_by_text('当天没有模拟成交。')).to_be_visible()
            for width in (1440, 1024, 768, 375):
                page.set_viewport_size({'width': width, 'height': 900})
                assert page.evaluate('document.documentElement.scrollWidth <= window.innerWidth'), width
            assert not errors, errors
            print(f"Paper UI verified at 1440/1024/768/375px; real API, {len(data['curve'])} ledger sessions.")
        finally:
            browser.close()


if __name__ == '__main__':
    main()
