"""Normalized macro facts and resilient macro-news retrieval."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from math import isfinite
import re
from typing import Callable, Iterable

import pandas as pd


DATE_FIELDS = ("日期", "月份", "时间", "发布时间", "date", "time")
FORECAST_FIELDS = ("预测值", "forecast", "consensus")
PREVIOUS_FIELDS = ("前值", "previous", "prior")

MACRO_SPECS = (
    ("macro_china_cpi_monthly", "CN", "CPI环比", "%", ("今值",)),
    ("macro_china_pmi", "CN", "制造业PMI", "指数", ("制造业-指数", "制造业")),
    ("macro_china_pmi", "CN", "非制造业PMI", "指数", ("非制造业-指数", "非制造业")),
    ("macro_china_money_supply", "CN", "M2同比", "%", ("货币和准货币(M2)-同比增长", "货币和准货币(M2)同比增长")),
    ("macro_china_gdp_yearly", "CN", "GDP同比", "%", ("今值", "现值", "value")),
    ("macro_usa_cpi_yoy", "US", "CPI同比", "%", ("今值",)),
    ("macro_usa_core_pce_price", "US", "核心PCE同比", "%", ("今值",)),
    ("macro_usa_non_farm", "US", "非农就业", "万人", ("今值",)),
    ("macro_usa_unemployment_rate", "US", "失业率", "%", ("今值",)),
    ("macro_usa_gdp_monthly", "US", "GDP年化季率", "%", ("今值",)),
    ("macro_usa_ism_pmi", "US", "ISM制造业PMI", "指数", ("今值",)),
)

FRESHNESS_DAYS = {
    "CPI环比": 75, "CPI同比": 75, "制造业PMI": 75, "非制造业PMI": 75,
    "M2同比": 75, "核心PCE同比": 90, "非农就业": 75, "失业率": 75,
    "GDP同比": 180, "GDP年化季率": 180, "ISM制造业PMI": 75,
}

CALENDAR_MATCH_RULES = {
    ("CN", "CPI环比"): (("CPI",), ("核心",)),
    ("CN", "制造业PMI"): (("制造业PMI",), ("非制造业", "RatingDog", "财新")),
    ("CN", "非制造业PMI"): (("非制造业PMI",), ()),
    ("CN", "M2同比"): (("M2", "同比"), ()),
    ("CN", "GDP同比"): (("GDP", "同比"), ()),
    ("US", "CPI同比"): (("CPI", "同比"), ("核心",)),
    ("US", "核心PCE同比"): (("核心PCE", "同比"), ()),
    ("US", "非农就业"): (("非农就业人口",), ()),
    ("US", "失业率"): (("失业率",), ()),
    ("US", "GDP年化季率"): (("GDP", "年化季率"), ()),
    ("US", "ISM制造业PMI"): (("ISM制造业", "指数"), ("就业", "新订单", "物价支付")),
}
CALENDAR_COUNTRIES = {"CN": "中国", "US": "美国"}


def _number(value) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if isfinite(number) else None


def _date(value) -> date | None:
    if value is None or (not isinstance(value, str) and pd.isna(value)):
        return None
    text = str(value).strip()
    month = re.search(r"(\d{4})年\s*(\d{1,2})月", text)
    if month:
        return date(int(month.group(1)), int(month.group(2)), 1)
    parsed = pd.to_datetime(text, errors="coerce")
    return parsed.date() if pd.notna(parsed) else None


def _first(row: pd.Series, fields: Iterable[str]):
    for field in fields:
        if field in row.index:
            value = row.get(field)
            if value is not None and not pd.isna(value):
                return value
    return None


def normalize_observation(
    frame: pd.DataFrame,
    *,
    country: str,
    metric: str,
    unit: str,
    value_fields: tuple[str, ...] = ("今值", "value"),
    date_fields: tuple[str, ...] = DATE_FIELDS,
    forecast_fields: tuple[str, ...] = FORECAST_FIELDS,
    previous_fields: tuple[str, ...] = PREVIOUS_FIELDS,
    as_of: date | None = None,
) -> dict | None:
    """Select the newest row with a real actual value, independent of sort order."""
    if frame is None or frame.empty:
        return None
    as_of = as_of or date.today()
    candidates = []
    release_dates = []
    for _, row in frame.iterrows():
        observed_on = _date(_first(row, date_fields))
        value = _number(_first(row, value_fields))
        if observed_on is None:
            continue
        if observed_on > as_of:
            if value is None:
                release_dates.append(observed_on)
            continue
        if value is None:
            continue
        candidates.append((observed_on, value, row))
    if not candidates:
        return None
    observed_on, value, row = max(candidates, key=lambda item: item[0])
    forecast = _number(_first(row, forecast_fields))
    previous = _number(_first(row, previous_fields))
    surprise = round(value - forecast, 4) if forecast is not None else None
    return {
        "country": country,
        "metric": metric,
        "date": observed_on.isoformat(),
        "value": value,
        "forecast": forecast,
        "previous": previous,
        "unit": unit,
        "surprise": surprise,
        "next_release_date": min(release_dates).isoformat() if release_dates else None,
    }


def _calendar_event_matches(observation: dict, country: str, title: str) -> bool:
    if country != CALENDAR_COUNTRIES.get(observation.get("country")):
        return False
    rule = CALENDAR_MATCH_RULES.get((observation.get("country"), observation.get("metric")))
    if rule is None:
        return False
    required, excluded = rule
    return all(token in title for token in required) and not any(token in title for token in excluded)


def attach_next_release_times(
    observations: list[dict],
    calendar_fetcher: Callable[[str], pd.DataFrame],
    *,
    as_of: date | None = None,
    lookahead_days: int = 45,
    workers: int = 6,
) -> list[dict]:
    """Attach the nearest scheduled China/US release from an economic calendar."""
    as_of = as_of or date.today()
    result = [dict(item) for item in observations]
    unresolved = set(range(len(result)))
    days = [
        (as_of + timedelta(days=offset)).strftime("%Y%m%d")
        for offset in range(1, lookahead_days + 1)
    ]

    def fetch(day: str):
        try:
            return calendar_fetcher(day)
        except Exception:
            return pd.DataFrame()

    if workers <= 1:
        frames = [fetch(day) for day in days]
    else:
        with ThreadPoolExecutor(max_workers=workers) as executor:
            frames = list(executor.map(fetch, days))

    for frame in frames:
        if frame is None or frame.empty:
            continue
        for _, row in frame.iterrows():
            country = str(row.get("地区") or row.get("国家") or "").strip()
            title = str(row.get("事件") or "").strip()
            released_at = pd.to_datetime(row.get("时间"), errors="coerce")
            if not title or pd.isna(released_at) or released_at.date() <= as_of:
                continue
            for index in list(unresolved):
                if _calendar_event_matches(result[index], country, title):
                    result[index]["next_release_at"] = released_at.strftime("%Y-%m-%d %H:%M")
                    unresolved.remove(index)
        if not unresolved:
            break

    return result


def fetch_recent_cctv(
    fetcher: Callable[[str], pd.DataFrame],
    *,
    as_of: date | None = None,
    lookback_days: int = 7,
) -> dict:
    """Return today's CCTV news, falling back to the most recent non-empty day."""
    as_of = as_of or date.today()
    errors = []
    for offset in range(max(0, lookback_days) + 1):
        source_day = as_of - timedelta(days=offset)
        try:
            frame = fetcher(source_day.strftime("%Y%m%d"))
        except Exception as exc:  # The caller surfaces source health separately.
            errors.append(str(exc))
            continue
        if frame is None or frame.empty:
            continue
        items = []
        for _, row in frame.iterrows():
            title = str(row.get("title", "")).strip()
            if not title:
                continue
            items.append(
                {
                    "title": title[:300],
                    "summary": str(row.get("content", "")).strip()[:1000],
                    "time": str(row.get("date", source_day.isoformat())),
                    "source": "央视新闻",
                    "url": "",
                    "source_tier": 2,
                }
            )
        if items:
            return {
                "items": items,
                "source_date": source_day.isoformat(),
                "status": "fresh" if offset == 0 else "cached",
                "error": "",
            }
    return {
        "items": [],
        "source_date": "",
        "status": "failed" if errors else "empty",
        "error": errors[-1] if errors else "",
    }


def build_macro_facts(ak_module=None, *, as_of: date | None = None) -> dict:
    """Build a normalized China/US macro fact bundle from available AkShare calls."""
    if ak_module is None:
        import akshare as ak_module

    as_of = as_of or date.today()
    frame_cache: dict[str, pd.DataFrame] = {}
    errors: dict[str, str] = {}
    observations = []
    health = []
    for function_name, country, metric, unit, value_fields in MACRO_SPECS:
        if function_name not in frame_cache and function_name not in errors:
            function = getattr(ak_module, function_name, None)
            if function is None:
                errors[function_name] = "source unavailable"
            else:
                try:
                    frame_cache[function_name] = function()
                except Exception as exc:
                    errors[function_name] = str(exc)
        observation = None
        if function_name in frame_cache:
            observation = normalize_observation(
                frame_cache[function_name],
                country=country,
                metric=metric,
                unit=unit,
                value_fields=value_fields,
                as_of=as_of,
            )
        if observation:
            age_days = (as_of - date.fromisoformat(observation["date"])).days
            freshness = "fresh" if age_days <= FRESHNESS_DAYS.get(metric, 90) else "stale"
            observation["source"] = f"AkShare · {function_name}"
            observation["freshness_status"] = freshness
            observation["age_days"] = age_days
            observations.append(observation)
            health.append(
                {
                    "source": function_name,
                    "metric": metric,
                    "status": "success" if freshness == "fresh" else "stale",
                    "data_as_of": observation["date"],
                    "error": "" if freshness == "fresh" else f"data is {age_days} days old",
                }
            )
        else:
            health.append(
                {
                    "source": function_name,
                    "metric": metric,
                    "status": "failed",
                    "data_as_of": "",
                    "error": errors.get(function_name, "no valid actual value"),
                }
            )
    calendar_fetcher = getattr(ak_module, "macro_info_ws", None)
    if calendar_fetcher is not None:
        observations = attach_next_release_times(
            observations,
            calendar_fetcher,
            as_of=as_of,
        )

    return {
        "observations": observations,
        "source_health": health,
        "generated_at": datetime_now_iso(),
    }


def build_macro_snapshot(ak_module=None, *, as_of: date | None = None) -> dict:
    """Collect macro facts and resilient domestic/global financial news."""
    if ak_module is None:
        import akshare as ak_module

    as_of = as_of or date.today()
    facts = build_macro_facts(ak_module, as_of=as_of)
    news = []
    health = list(facts["source_health"])

    cctv_fetcher = getattr(ak_module, "news_cctv", None)
    if cctv_fetcher:
        cctv = fetch_recent_cctv(cctv_fetcher, as_of=as_of)
        news.extend(cctv["items"])
        health.append({
            "source": "news_cctv", "metric": "国内政策新闻",
            "status": "success" if cctv["items"] else cctv["status"],
            "data_as_of": cctv["source_date"], "error": cctv["error"],
        })
    else:
        health.append({
            "source": "news_cctv", "metric": "国内政策新闻", "status": "failed",
            "data_as_of": "", "error": "source unavailable",
        })

    global_fetcher = getattr(ak_module, "stock_news_main_cx", None)
    if global_fetcher:
        try:
            frame = global_fetcher()
            for _, row in frame.iterrows():
                summary = str(row.get("summary", "")).strip()
                tag = str(row.get("tag", "")).strip()
                if not summary or tag == "周刊提前读":
                    continue
                news.append({
                    "title": summary[:300], "summary": summary[:1200], "time": "",
                    "source": f"财新 · {tag}" if tag else "财新",
                    "url": "", "source_tier": 2,
                })
            health.append({
                "source": "stock_news_main_cx", "metric": "全球财经新闻",
                "status": "success" if frame is not None and not frame.empty else "empty",
                "data_as_of": as_of.isoformat(), "error": "",
            })
        except Exception as exc:
            health.append({
                "source": "stock_news_main_cx", "metric": "全球财经新闻",
                "status": "failed", "data_as_of": "", "error": str(exc),
            })
    else:
        health.append({
            "source": "stock_news_main_cx", "metric": "全球财经新闻",
            "status": "failed", "data_as_of": "", "error": "source unavailable",
        })

    return {
        **facts,
        "news": news[:80],
        "source_health": health,
        "upcoming_events": [],
    }


def datetime_now_iso() -> str:
    from datetime import datetime

    return datetime.now().astimezone().isoformat()
