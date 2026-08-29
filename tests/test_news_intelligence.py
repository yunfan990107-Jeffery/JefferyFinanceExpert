from datetime import date


def test_merge_news_deduplicates_same_event_and_preserves_all_sources():
    from core.news_intelligence import merge_news_items

    merged = merge_news_items(
        [
            {"title": "公司发布重大资产重组公告", "source": "上海证券交易所", "time": "2026-08-15 09:00"},
            {"title": "公司发布：重大资产重组公告！", "source": "财联社", "time": "2026-08-15 09:05"},
            {"title": "股吧热议公司重组", "source": "东方财富股吧", "time": "2026-08-15 09:10"},
        ],
        code="600000",
    )

    assert len(merged) == 2
    assert merged[0]["source_tier"] == 1
    assert {source["name"] for source in merged[0]["sources"]} == {"上海证券交易所", "财联社"}
    assert merged[1]["source_tier"] == 4


def test_quality_gate_does_not_allow_social_media_to_set_direction():
    from core.news_intelligence import evaluate_source_quality

    social_only = [{"source": "东方财富股吧", "source_tier": 4}]
    two_mainstream = [
        {"source": "财联社", "source_tier": 2},
        {"source": "证券时报", "source_tier": 2},
    ]

    assert evaluate_source_quality(social_only)["direction_allowed"] is False
    assert evaluate_source_quality(two_mainstream)["direction_allowed"] is True


def test_market_reaction_uses_trading_sessions_after_event():
    from core.news_intelligence import calculate_market_reaction

    prices = [
        {"date": "2026-08-10", "close": 10.0, "volume": 100},
        {"date": "2026-08-11", "close": 11.0, "volume": 200},
        {"date": "2026-08-12", "close": 10.5, "volume": 120},
        {"date": "2026-08-13", "close": 12.0, "volume": 180},
        {"date": "2026-08-14", "close": 15.0, "volume": 300},
    ]

    reaction = calculate_market_reaction(prices, date(2026, 8, 10))

    assert reaction["return_1d"] == 10.0
    assert reaction["return_3d"] == 20.0
    assert reaction["return_5d"] is None
    assert reaction["volume_ratio_1d"] == 2.0
