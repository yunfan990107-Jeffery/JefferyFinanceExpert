import json
from datetime import date, timedelta


def _news(title, day="2026-08-15", source="上海证券交易所"):
    return {"title": title, "summary": title, "time": day, "source": source, "url": "https://example.test/item"}


def test_identical_watch_news_skips_second_ai_call(tmp_path):
    from core.intelligence_service import IntelligenceService
    from core.intelligence_store import IntelligenceStore

    store = IntelligenceStore(tmp_path / "intelligence.sqlite")
    store.add_watch("600000", "浦发银行")
    calls = []

    def fake_ai(_system, prompt, **_kwargs):
        calls.append(prompt)
        return json.dumps(
            {
                "headline": "公告影响中性",
                "today_summary": "公司发布公告",
                "rolling_7d_summary": "近七日影响中性",
                "direction": "中性",
                "strength": "弱",
                "horizon": "1-3日",
                "confidence": 70,
                "pricing_state": "等待市场验证",
                "reasons": ["公告已确认"],
                "risks": [],
                "watch_conditions": ["观察后续公告"],
            },
            ensure_ascii=False,
        )

    service = IntelligenceService(
        store,
        stock_news_fetcher=lambda _code, _name, _limit: [_news("日常经营公告")],
        ai_chat=fake_ai,
        price_loader=lambda _code: [],
    )

    first = service.refresh_watch("600000", "浦发银行")
    second = service.refresh_watch("600000", "浦发银行")

    assert first["updated"] is True
    assert second["updated"] is False
    assert second["reason"] == "no_change"
    assert len(calls) == 1


def test_new_event_prompt_contains_previous_rolling_report(tmp_path):
    from core.intelligence_service import IntelligenceService
    from core.intelligence_store import IntelligenceStore

    store = IntelligenceStore(tmp_path / "intelligence.sqlite")
    today = date.today().isoformat()
    yesterday = (date.today() - timedelta(days=1)).isoformat()
    batches = [[_news("第一条公告", yesterday)], [_news("第二条公告", today)]]
    prompts = []

    def fetcher(_code, _name, _limit):
        return batches.pop(0)

    def fake_ai(_system, prompt, **_kwargs):
        prompts.append(prompt)
        return json.dumps(
            {
                "headline": "影响可控",
                "today_summary": "新增事件已纳入",
                "rolling_7d_summary": "这是保存的七日判断",
                "direction": "中性",
                "strength": "弱",
                "horizon": "1-3日",
                "confidence": 65,
                "pricing_state": "部分定价",
                "reasons": ["官方公告"],
                "risks": [],
                "watch_conditions": [],
            },
            ensure_ascii=False,
        )

    service = IntelligenceService(store, stock_news_fetcher=fetcher, ai_chat=fake_ai, price_loader=lambda _code: [])
    service.refresh_watch("600000", "浦发银行")
    service.refresh_watch("600000", "浦发银行")

    assert len(prompts) == 2
    assert "这是保存的七日判断" in prompts[1]
    assert "第二条公告" in prompts[1]


def test_watch_analysis_excludes_news_older_than_seven_days(tmp_path):
    from core.intelligence_service import IntelligenceService
    from core.intelligence_store import IntelligenceStore

    store = IntelligenceStore(tmp_path / "intelligence.sqlite")
    prompts = []

    def fake_ai(_system, prompt, **_kwargs):
        prompts.append(prompt)
        return json.dumps(
            {
                "headline": "近期信息偏中性", "today_summary": "有一条新增信息",
                "rolling_7d_summary": "近七日仅保留有效窗口", "direction": "中性",
                "strength": "弱", "horizon": "1-3日", "confidence": 60,
                "pricing_state": "等待市场验证", "reasons": [], "risks": [],
                "watch_conditions": [],
            },
            ensure_ascii=False,
        )

    today = date.today()
    old_day = today.replace(year=today.year - 1).isoformat()
    service = IntelligenceService(
        store,
        stock_news_fetcher=lambda _code, _name, _limit: [
            _news("过期旧闻", old_day),
            _news("今日公告", today.isoformat()),
        ],
        ai_chat=fake_ai,
        price_loader=lambda _code: [],
    )

    service.refresh_watch("600000", "浦发银行")

    assert "今日公告" in prompts[0]
    assert "过期旧闻" not in prompts[0]


def test_identical_macro_facts_skip_second_ai_call(tmp_path):
    from core.intelligence_service import IntelligenceService
    from core.intelligence_store import IntelligenceStore

    store = IntelligenceStore(tmp_path / "intelligence.sqlite")
    calls = []
    snapshot = {
        "observations": [
            {"country": "US", "metric": "非农就业", "date": "2026-08-07", "value": 12.5, "forecast": 10.0}
        ],
        "news": [{"title": "美联储表态", "source": "Federal Reserve", "source_tier": 1}],
        "source_health": [{"source": "美国非农", "status": "success"}],
        "upcoming_events": [],
    }

    def fake_ai(_system, prompt, **_kwargs):
        calls.append(prompt)
        return json.dumps(
            {
                "headline": "非农偏强压制降息预期",
                "market_regime": "流动性偏紧",
                "china_summary": "A股成长估值短期承压",
                "us_summary": "就业保持韧性",
                "key_changes": ["非农高于预期"],
                "transmission_paths": [
                    {"cause": "非农偏强", "channel": "美债收益率", "assets": ["A股科技"], "direction": "偏空", "horizon": "1-2周"}
                ],
                "asset_impacts": {"A股": "结构性承压", "黄金": "偏空"},
                "economic_data_impacts": [
                    {
                        "country": "US",
                        "metric": "非农就业",
                        "direction": "负面",
                        "summary": "就业高于预期，降息预期后移并压制成长估值",
                    }
                ],
                "benefit_sectors": [],
                "pressure_sectors": ["科技成长"],
                "portfolio_relevance": "关注成长基金",
                "watchlist_relevance": "关注科技股",
                "upcoming_events": [],
                "risks": ["数据修正"],
                "confidence": 78,
            },
            ensure_ascii=False,
        )

    service = IntelligenceService(store, ai_chat=fake_ai)
    first = service.refresh_macro(snapshot)
    second = service.refresh_macro(snapshot)

    assert first["updated"] is True
    assert second["updated"] is False
    assert len(calls) == 1
    assert first["report"]["transmission_paths"][0]["assets"] == ["A股科技"]
    prompt = json.loads(calls[0])
    impact_schema = prompt["required_schema"]["economic_data_impacts"][0]
    assert impact_schema == {
        "country": "CN|US",
        "metric": "string，与 current_facts.observations 中的指标名一致",
        "direction": "正面|负面|中性",
        "summary": "string，说明该项数据通过何种渠道影响股市",
    }
