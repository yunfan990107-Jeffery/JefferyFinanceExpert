from datetime import date

import pandas as pd


def test_normalize_observation_selects_latest_non_empty_actual_from_ascending_frame():
    from core.macro_intelligence import normalize_observation

    frame = pd.DataFrame(
        [
            {"日期": "2026-07-10", "今值": 2.7, "预测值": 2.8, "前值": 2.6},
            {"日期": "2026-08-12", "今值": 2.9, "预测值": 2.8, "前值": 2.7},
            {"日期": "2026-09-11", "今值": None, "预测值": 3.0, "前值": 2.9},
            {"日期": "2026-10-13", "今值": None, "预测值": None, "前值": 2.9},
        ]
    )

    result = normalize_observation(
        frame,
        country="US",
        metric="CPI同比",
        unit="%",
        value_fields=("今值",),
        as_of=date(2026, 8, 20),
    )

    assert result == {
        "country": "US",
        "metric": "CPI同比",
        "date": "2026-08-12",
        "value": 2.9,
        "forecast": 2.8,
        "previous": 2.7,
        "unit": "%",
        "surprise": 0.1,
        "next_release_date": "2026-09-11",
    }


def test_normalize_observation_handles_descending_month_and_field_aliases():
    from core.macro_intelligence import normalize_observation

    frame = pd.DataFrame(
        [
            {"月份": "2026年07月份", "制造业-指数": 49.2, "非制造业-指数": 49.0},
            {"月份": "2026年06月份", "制造业-指数": 49.7, "非制造业-指数": 50.5},
            {"月份": "2008年01月份", "制造业-指数": 53.0, "非制造业-指数": 60.2},
        ]
    )

    result = normalize_observation(
        frame,
        country="CN",
        metric="制造业PMI",
        unit="指数",
        value_fields=("制造业-指数", "制造业"),
    )

    assert result["date"] == "2026-07-01"
    assert result["value"] == 49.2
    assert result["forecast"] is None
    assert result["previous"] is None
    assert result["next_release_date"] is None


def test_fetch_recent_cctv_falls_back_to_latest_day_with_news():
    from core.macro_intelligence import fetch_recent_cctv

    calls = []

    def fetcher(day):
        calls.append(day)
        if day == "20260814":
            return pd.DataFrame(
                [{"date": "20260814", "title": "政策新闻", "content": "政策内容"}]
            )
        return pd.DataFrame(columns=["date", "title", "content"])

    result = fetch_recent_cctv(fetcher, as_of=date(2026, 8, 15), lookback_days=3)

    assert calls == ["20260815", "20260814"]
    assert result["source_date"] == "2026-08-14"
    assert result["status"] == "cached"
    assert result["items"][0]["title"] == "政策新闻"


def test_build_macro_facts_normalizes_china_and_us_sources():
    from core.macro_intelligence import build_macro_facts

    class FakeAk:
        @staticmethod
        def macro_china_cpi_monthly():
            return pd.DataFrame([{"日期": "2026-08-10", "今值": 0.4, "预测值": 0.3, "前值": 0.2}])

        @staticmethod
        def macro_china_pmi():
            return pd.DataFrame([{"月份": "2026年07月份", "制造业-指数": 49.2, "非制造业-指数": 49.0}])

        @staticmethod
        def macro_china_money_supply():
            return pd.DataFrame([{"月份": "2026年07月份", "货币和准货币(M2)-同比增长": 7.7}])

        @staticmethod
        def macro_usa_cpi_yoy():
            return pd.DataFrame([{"时间": "2026-08-01", "今值": 3.4, "前值": 3.2}])

        @staticmethod
        def macro_usa_non_farm():
            return pd.DataFrame([{"日期": "2026-08-07", "今值": 12.5, "预测值": 10.0, "前值": 14.0}])

    result = build_macro_facts(FakeAk(), as_of=date(2026, 8, 15))
    facts = {(item["country"], item["metric"]): item for item in result["observations"]}

    assert facts[("CN", "CPI环比")]["value"] == 0.4
    assert facts[("CN", "制造业PMI")]["value"] == 49.2
    assert facts[("CN", "M2同比")]["value"] == 7.7
    assert facts[("US", "CPI同比")]["value"] == 3.4
    assert facts[("US", "非农就业")]["surprise"] == 2.5
    assert any(item["status"] == "success" for item in result["source_health"])


def test_build_macro_facts_marks_old_observation_as_stale():
    from core.macro_intelligence import build_macro_facts

    class FakeAk:
        @staticmethod
        def macro_china_cpi_monthly():
            return pd.DataFrame([{"日期": "2025-01-01", "今值": 0.1}])

    result = build_macro_facts(FakeAk(), as_of=date(2026, 8, 15))

    cpi = next(item for item in result["observations"] if item["metric"] == "CPI环比")
    health = next(item for item in result["source_health"] if item["metric"] == "CPI环比")
    assert cpi["freshness_status"] == "stale"
    assert health["status"] == "stale"


def test_attach_next_release_times_matches_country_metric_and_nearest_event():
    from core.macro_intelligence import attach_next_release_times

    observations = [
        {"country": "CN", "metric": "制造业PMI", "next_release_date": None},
        {"country": "CN", "metric": "CPI环比", "next_release_date": None},
        {"country": "US", "metric": "非农就业", "next_release_date": None},
        {"country": "US", "metric": "ISM制造业PMI", "next_release_date": None},
    ]

    def fetcher(day):
        events = {
            "20260831": [
                {"时间": "2026-08-31 09:30:00", "地区": "中国", "事件": "中国8月官方制造业PMI"},
            ],
            "20260901": [
                {"时间": "2026-09-01 22:00:00", "地区": "美国", "事件": "美国8月ISM制造业指数"},
            ],
            "20260904": [
                {"时间": "2026-09-04 20:30:00", "地区": "美国", "事件": "美国8月非农就业人口变动"},
            ],
            "20260905": [
                {"时间": "2026-09-05 09:30:00", "地区": "中国", "事件": "中国8月CPI同比"},
            ],
        }
        return pd.DataFrame(events.get(day, []))

    result = attach_next_release_times(
        observations,
        fetcher,
        as_of=date(2026, 8, 30),
        lookahead_days=6,
        workers=1,
    )

    assert result[0]["next_release_at"] == "2026-08-31 09:30"
    assert result[1]["next_release_at"] == "2026-09-05 09:30"
    assert result[2]["next_release_at"] == "2026-09-04 20:30"
    assert result[3]["next_release_at"] == "2026-09-01 22:00"
