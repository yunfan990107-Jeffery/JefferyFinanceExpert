import json
from pathlib import Path

from playwright.sync_api import sync_playwright


overview = {
    "macro": {
        "headline": "中美经济数据影响分化",
        "confidence": 78,
        "market_regime": "震荡分化",
        "china_summary": "制造业景气回升。",
        "us_summary": "就业偏强压制降息预期。",
        "observations": [
            {"country": "CN", "metric": "制造业PMI", "value": 50.4, "forecast": 50.1, "previous": 49.8, "unit": "指数", "date": "2026-08-01", "next_release_at": "2026-08-31 09:30"},
            {"country": "US", "metric": "非农就业", "value": 18, "forecast": 15, "previous": 16, "unit": "万人", "date": "2026-08-07", "next_release_at": "2026-09-04 20:30"},
        ],
        "economic_data_impacts": [
            {"country": "CN", "metric": "制造业PMI", "direction": "正面", "summary": "制造业重回扩张，对A股周期板块形成支撑。"},
            {"country": "US", "metric": "非农就业", "direction": "负面", "summary": "就业偏强推迟降息预期，压制成长股估值。"},
        ],
        "transmission_paths": [],
        "asset_impacts": {},
        "news": [],
        "source_health": [],
    },
    "macro_created_at": "2026-08-20T22:00:00+08:00",
    "watchlist": [],
    "latest_run": None,
}


with sync_playwright() as playwright:
    browser = playwright.chromium.launch(headless=True)
    page = browser.new_page(viewport={"width": 1440, "height": 1000})

    def handle_api(route):
        payload = overview if route.request.url.endswith("/api/intelligence/overview") else []
        route.fulfill(status=200, content_type="application/json", body=json.dumps({"data": payload}, ensure_ascii=False))

    page.route("**/api/**", handle_api)
    page.goto("http://127.0.0.1:3000")
    page.wait_for_load_state("networkidle")
    page.get_by_text("信息总览", exact=True).click()
    page.get_by_role("region", name="中国关键经济数据").wait_for()

    china = page.get_by_role("region", name="中国关键经济数据")
    usa = page.get_by_role("region", name="美国关键经济数据")
    assert "制造业PMI" in china.inner_text()
    assert "前值 49.8" in china.inner_text()
    assert "下次公布：2026-08-31 09:30（北京时间）" in china.inner_text()
    assert "非农就业" in usa.inner_text()
    assert china.locator(".macro-impact-positive b").evaluate("el => getComputedStyle(el).color") == "rgb(220, 38, 38)"
    assert usa.locator(".macro-impact-negative b").evaluate("el => getComputedStyle(el).color") == "rgb(5, 150, 105)"

    output = Path(".planning/2026-08-20-macro-data-impact/macro-impact.png").resolve()
    page.screenshot(path=str(output), full_page=True)
    print(f"UI_OK screenshot={output}")
    browser.close()
