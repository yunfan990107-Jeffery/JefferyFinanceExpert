"""Read-only browser check; sample chart data is intercepted inside one test page."""
from copy import deepcopy
import json
from pathlib import Path
import sqlite3
import sys
from urllib.request import urlopen

from playwright.sync_api import expect, sync_playwright

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from core import long_term

OUT = REPO / "投资管理与规划/界面验证/总览整合-2026-11-11"


def ledger_contents():
    with sqlite3.connect(long_term.DB) as db:
        return {name:db.execute("SELECT * FROM " + name + " ORDER BY rowid").fetchall()
                for (name,) in db.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name")}


def fixture(data):
    sample = deepcopy(data)
    sample["snapshots"] = [{"date":day,"value":value,"reserve":0,"note":"仅用于界面测试",
        "values":dict.fromkeys(long_term.ASSETS,0) | {"nasdaq":value*.6,"cash":value*.4}}
        for day,value in (("2026-01-01",100000),("2026-06-01",123000),("2026-11-10",126000))]
    sample["flows"] = [{"id":"test-only","date":"2026-05-31","kind":"salary","amount":20000,"period":"2026-05"}]
    sample["timeline"], sample["summary"] = long_term.performance(sample["snapshots"],sample["flows"])
    return sample


def verify():
    OUT.mkdir(parents=True,exist_ok=True)
    before = ledger_contents()
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            for port in (3000,3081):
                url = f"http://127.0.0.1:{port}"
                with urlopen(url + "/api/long-term",timeout=20) as response:
                    data = json.load(response)
                page = browser.new_page(viewport={"width":1440,"height":1000})
                errors = []
                page.on("pageerror",lambda error:errors.append(str(error)))
                page.goto(url + "/?invest=overview")
                page.wait_for_load_state("networkidle")
                nav = page.get_by_role("navigation",name="长期投资页面视图")
                assert nav.get_by_role("button").all_text_contents() == ["投资总览","投资记录"]
                performance = page.get_by_role("region",name="收益走势")
                expect(performance).to_be_visible()
                expect(page.get_by_role("table",name="资产配置对照")).to_be_visible()
                expect(page.get_by_role("region",name="投资管家")).to_be_visible()
                assert page.get_by_text("高级选项 · 手动情景试算",exact=True).count() == 0
                if not data["snapshots"]:
                    expect(performance.get_by_text("0 / 2",exact=True)).to_be_visible()
                    expect(performance.get_by_role("button",name="记录完整估值")).to_be_visible()
                    assert performance.get_by_role("img",name="投资净增值曲线").count() == 0
                page.screenshot(path=str(OUT / f"真实账本-桌面-{port}.png"),full_page=True)
                for width in (1024,768,390):
                    page.set_viewport_size({"width":width,"height":900})
                    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth"), (port,width)
                page.screenshot(path=str(OUT / f"真实账本-手机-{port}.png"),full_page=True)
                for legacy in ("performance","holdings"):
                    page.goto(url + f"/?invest={legacy}")
                    expect(page.get_by_role("region",name="收益走势")).to_be_visible()
                    expect(page.get_by_role("table",name="资产配置对照")).to_be_visible()
                page.close()

                sample = fixture(data)
                demo = browser.new_page(viewport={"width":1440,"height":1000})
                demo.on("pageerror",lambda error:errors.append(str(error)))
                demo.route("**/api/long-term/manager/refresh",lambda route:route.fulfill(json=sample))
                demo.goto(url + "/?invest=overview")
                demo.wait_for_load_state("networkidle")
                demo.evaluate("""() => { const banner=document.createElement('div'); banner.textContent='仅用于界面验证的测试数据 · 非实盘';
                    banner.style.cssText='position:fixed;right:12px;bottom:12px;background:#853b14;color:white;padding:10px 14px;z-index:9999;border-radius:8px;font-size:13px'; document.body.append(banner); }""")
                expect(demo.get_by_role("img",name="投资净增值曲线")).to_be_visible()
                demo.get_by_role("button",name="累计收益率曲线",exact=True).click()
                expect(demo.get_by_role("img",name="按累计净投入计算的收益率曲线")).to_be_visible()
                demo.get_by_role("button",name="资产与本金",exact=True).click()
                chart = demo.get_by_role("img",name="真实市值与本金曲线")
                expect(chart).to_be_visible()
                chart.focus()
                chart.press("ArrowLeft")
                expect(demo.locator(".lt-chart-detail").get_by_text("2026-06-01",exact=True)).to_be_visible()
                demo.screenshot(path=str(OUT / f"测试数据-收益曲线-桌面-{port}.png"),full_page=True)
                demo.set_viewport_size({"width":390,"height":844})
                expect(chart).to_be_visible()
                assert demo.evaluate("document.documentElement.scrollWidth <= innerWidth"), "sample mobile overflow"
                demo.screenshot(path=str(OUT / f"测试数据-收益曲线-手机-{port}.png"),full_page=True)
                demo.close()
                assert not errors, errors
                print(f"PASS {port}: unified overview, honest live state, sample chart/keyboard, legacy links, 1440/1024/768/390px")
        finally:
            browser.close()
    assert ledger_contents() == before, "persistent ledger changed"
    print("PASS: snapshots, holdings, flows, plans and all ledger rows unchanged")


if __name__ == "__main__":
    verify()
