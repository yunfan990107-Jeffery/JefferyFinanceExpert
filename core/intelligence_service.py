"""Incremental AI analysis for macro facts and watched-stock news."""

from __future__ import annotations

from datetime import date, datetime, timedelta
import hashlib
import json
from pathlib import Path
import sqlite3
import uuid

from core.intelligence_store import DB, IntelligenceStore
from core.llm_client import chat
from core.macro_intelligence import build_macro_snapshot
from core.news_intelligence import (
    calculate_market_reaction,
    evaluate_source_quality,
    merge_news_items,
)
from core.stock_news import search_news


WATCH_SYSTEM_PROMPT = """你是A股新闻影响分析器。只使用输入中的事实、来源等级、历史滚动判断和市场反应。
输出严格 JSON，不给买卖、目标价或仓位建议。社交媒体只能影响热度、分歧和风险，不能单独决定方向。
明确区分事实与推断，并给出短期方向、强度、周期、置信度、定价状态、理由、风险和验证条件。"""

MACRO_SYSTEM_PROMPT = """你是中美宏观市场判断分析器。只使用输入中的结构化宏观事实、政策新闻和来源状态，输出严格 JSON。
以A股为核心，同时分析港股、美股、人民币和黄金。必须给出中美跨市场传导链：起因、渠道、受影响资产、方向和持续时间。
逐项解释 current_facts.observations 中每个中美经济指标对股市的影响，方向只能为正面、负面或中性；解释必须说明传导渠道。
事实与推断分开，不给买卖、目标价或仓位建议；数据缺失或冲突时降低置信度。"""


def _hash_items(items: list[dict]) -> str:
    fingerprints = sorted(item["fingerprint"] for item in items)
    return hashlib.sha256("|".join(fingerprints).encode("utf-8")).hexdigest()


def _parse_event_date(item: dict) -> date:
    text = str(item.get("published_at") or "")[:10]
    try:
        return date.fromisoformat(text)
    except ValueError:
        return date.today()


def _default_price_loader(code: str, database: str | Path = DB) -> list[dict]:
    connection = sqlite3.connect(database)
    rows = connection.execute(
        "SELECT date,close,volume FROM daily_k WHERE code=? ORDER BY date DESC LIMIT 40",
        (str(code),),
    ).fetchall()
    connection.close()
    return [{"date": row[0], "close": row[1], "volume": row[2]} for row in reversed(rows)]


class IntelligenceService:
    def __init__(
        self,
        store: IntelligenceStore,
        *,
        stock_news_fetcher=search_news,
        ai_chat=chat,
        price_loader=_default_price_loader,
        macro_snapshot_builder=build_macro_snapshot,
    ):
        self.store = store
        self.stock_news_fetcher = stock_news_fetcher
        self.ai_chat = ai_chat
        self.price_loader = price_loader
        self.macro_snapshot_builder = macro_snapshot_builder

    def queue_refresh(self) -> dict:
        run_id = uuid.uuid4().hex
        return self.store.create_update_run(run_id)

    def run_refresh(self, run_id: str) -> dict:
        """Refresh macro and every watched stock while persisting visible progress."""
        run = self.store.get_update_run(run_id)
        if run is None:
            run = self.store.create_update_run(run_id)
        try:
            self.store.update_run(run_id, status="running", stage="采集宏观数据与新闻", progress=5)
            snapshot = self.macro_snapshot_builder()
            self.store.update_run(run_id, status="running", stage="生成宏观综合判断", progress=25)
            self.refresh_macro(snapshot)

            watchlist = self.store.list_watchlist()
            total = max(1, len(watchlist))
            for index, item in enumerate(watchlist):
                progress = 35 + int(index / total * 55)
                self.store.update_run(
                    run_id, status="running",
                    stage=f"分析特别关注：{item['name']}（{index + 1}/{len(watchlist)}）",
                    progress=progress,
                )
                self.refresh_watch(item["code"], item["name"])
            return self.store.update_run(
                run_id, status="complete", stage="信息情报已更新", progress=100
            )
        except Exception as exc:
            self.store.update_run(
                run_id, status="failed", stage="更新失败", progress=100, error=str(exc)
            )
            raise

    def refresh_macro(self, snapshot: dict) -> dict:
        material = {
            "observations": snapshot.get("observations", []),
            "news": snapshot.get("news", []),
            "upcoming_events": snapshot.get("upcoming_events", []),
        }
        encoded = json.dumps(material, ensure_ascii=False, sort_keys=True, default=str)
        content_hash = hashlib.sha256(encoded.encode("utf-8")).hexdigest()
        previous = self.store.get_latest_report("macro", "global")
        if previous and previous["content_hash"] == content_hash:
            return {"updated": False, "reason": "no_change", "report": previous["payload"]}

        prompt_payload = {
            "current_facts": material,
            "source_health": snapshot.get("source_health", []),
            "previous_report": previous["payload"] if previous else None,
            "required_schema": {
                "headline": "string",
                "market_regime": "string",
                "china_summary": "string",
                "us_summary": "string",
                "key_changes": ["string"],
                "transmission_paths": [
                    {"cause": "string", "channel": "string", "assets": ["string"], "direction": "string", "horizon": "string"}
                ],
                "asset_impacts": {"A股": "string", "港股": "string", "美股": "string", "人民币": "string", "黄金": "string"},
                "economic_data_impacts": [
                    {
                        "country": "CN|US",
                        "metric": "string，与 current_facts.observations 中的指标名一致",
                        "direction": "正面|负面|中性",
                        "summary": "string，说明该项数据通过何种渠道影响股市",
                    }
                ],
                "benefit_sectors": ["string"],
                "pressure_sectors": ["string"],
                "portfolio_relevance": "string",
                "watchlist_relevance": "string",
                "upcoming_events": ["string"],
                "risks": ["string"],
                "confidence": "0-100 integer",
            },
        }
        try:
            raw = self.ai_chat(
                MACRO_SYSTEM_PROMPT,
                json.dumps(prompt_payload, ensure_ascii=False, default=str),
                max_tokens=1600,
                json_mode=True,
                thinking="disabled",
            )
        except Exception as exc:
            if previous:
                return {
                    "updated": False,
                    "reason": "ai_failed_previous_preserved",
                    "error": str(exc),
                    "report": previous["payload"],
                }
            raw = ""
        try:
            payload = json.loads(str(raw).strip().removeprefix("```json").removesuffix("```").strip())
        except (TypeError, json.JSONDecodeError):
            payload = {
                "headline": "本次宏观 AI 判断未更新",
                "market_regime": "数据不足",
                "china_summary": "",
                "us_summary": "",
                "key_changes": [],
                "transmission_paths": [],
                "asset_impacts": {},
                "economic_data_impacts": [],
                "benefit_sectors": [],
                "pressure_sectors": [],
                "portfolio_relevance": "",
                "watchlist_relevance": "",
                "upcoming_events": [],
                "risks": ["AI 返回格式异常"],
                "confidence": 0,
            }
        failed_sources = [
            item for item in snapshot.get("source_health", []) if item.get("status") != "success"
        ]
        if failed_sources:
            payload["confidence"] = max(0, int(payload.get("confidence") or 0) - min(30, len(failed_sources) * 3))
        payload.update(
            {
                "observations": snapshot.get("observations", []),
                "news": snapshot.get("news", []),
                "source_health": snapshot.get("source_health", []),
                "data_status": "partial" if failed_sources else "complete",
                "generated_at": datetime.now().astimezone().isoformat(),
            }
        )
        self.store.save_report("macro", "global", content_hash, payload, status="complete")
        return {"updated": True, "reason": "new_content", "report": payload}

    def refresh_watch(self, code: str, name: str) -> dict:
        raw_items = self.stock_news_fetcher(str(code), str(name), 30) or []
        current_items = merge_news_items(raw_items, code=str(code))
        previous = self.store.get_latest_report("watch", str(code))
        if not current_items and previous:
            return {
                "updated": False,
                "reason": "source_empty_previous_preserved",
                "report": previous["payload"],
            }
        inserted = set(self.store.upsert_news(current_items))
        rolling_since = (date.today() - timedelta(days=6)).isoformat()
        recent_items = self.store.list_news(str(code), limit=100, since=rolling_since)
        content_hash = _hash_items(recent_items)
        if previous and previous["content_hash"] == content_hash:
            return {
                "updated": False,
                "reason": "no_change",
                "report": previous["payload"],
            }

        price_rows = self.price_loader(str(code)) or []
        new_items = [item for item in recent_items if item["fingerprint"] in inserted]
        reactions = [
            {
                "fingerprint": item["fingerprint"],
                **calculate_market_reaction(price_rows, _parse_event_date(item)),
            }
            for item in new_items
        ]
        quality = evaluate_source_quality(recent_items)
        prompt_payload = {
            "code": str(code),
            "name": str(name),
            "today_new_events": new_items,
            "rolling_7d_events": recent_items,
            "previous_rolling_report": previous["payload"] if previous else None,
            "market_reactions": reactions,
            "source_quality": quality,
            "required_schema": {
                "headline": "string",
                "today_summary": "string",
                "rolling_7d_summary": "string",
                "direction": "利好|中性|利空|多空分歧",
                "strength": "弱|中|强",
                "horizon": "1-3日|3-5日|1-2周",
                "confidence": "0-100 integer",
                "pricing_state": "尚未定价|部分定价|基本定价|反向交易|等待市场验证",
                "reasons": ["string"],
                "risks": ["string"],
                "watch_conditions": ["string"],
            },
        }
        try:
            raw = self.ai_chat(
                WATCH_SYSTEM_PROMPT,
                json.dumps(prompt_payload, ensure_ascii=False, default=str),
                max_tokens=1200,
                json_mode=True,
                thinking="disabled",
            )
        except Exception as exc:
            if previous:
                return {
                    "updated": False,
                    "reason": "ai_failed_previous_preserved",
                    "error": str(exc),
                    "report": previous["payload"],
                }
            raw = ""
        try:
            payload = json.loads(str(raw).strip().removeprefix("```json").removesuffix("```").strip())
        except (TypeError, json.JSONDecodeError):
            payload = {
                "headline": "本次 AI 分析未更新",
                "today_summary": "已保存新增事实，AI 返回格式异常。",
                "rolling_7d_summary": (previous or {}).get("payload", {}).get("rolling_7d_summary", "暂无有效判断"),
                "direction": (previous or {}).get("payload", {}).get("direction", "中性"),
                "strength": "弱",
                "horizon": "1-3日",
                "confidence": 0,
                "pricing_state": "等待市场验证",
                "reasons": [],
                "risks": ["AI 返回格式异常"],
                "watch_conditions": [],
            }
        if not quality["direction_allowed"]:
            payload["direction"] = (previous or {}).get("payload", {}).get("direction", "中性")
            payload["confidence"] = min(int(payload.get("confidence") or 0), 40)
        payload.update(
            {
                "code": str(code),
                "name": str(name),
                "new_event_count": len(new_items),
                "events": recent_items,
                "market_reactions": reactions,
                "source_quality": quality,
                "generated_at": datetime.now().astimezone().isoformat(),
            }
        )
        self.store.save_report("watch", str(code), content_hash, payload, status="complete")
        return {"updated": True, "reason": "new_content", "report": payload}
