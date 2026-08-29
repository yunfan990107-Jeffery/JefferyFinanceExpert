"""End-to-end orchestration for strict AI stock research jobs."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
from datetime import datetime, timedelta
from uuid import uuid4

import pandas as pd

from core.macro import get_macro_snapshot
from core.research_analyzers import run_analyzers
from core.research_decision import DecisionValidationError, synthesize_report
from core.research_models import ResearchJob, ResearchReport, SourceStamp, ZgSignal
from core.research_store import ResearchStore, evaluate_lifecycle
from core.research_zg import build_zg_bundle, prepare_zg_frame, run_screeners
from core.stock_events import get_stock_events
from core.stock_news import search_news

logger = logging.getLogger(__name__)

STAGES = {
    "snapshot": 10,
    "quality_gate": 20,
    "z_ge": 35,
    "analyzers": 65,
    "decision": 85,
    "persist": 95,
    "complete": 100,
}


def _json_facts(value):
    return json.loads(json.dumps(value, ensure_ascii=False, default=str))


class ResearchService:
    def __init__(self, provider, store: ResearchStore):
        self.provider = provider
        self.store = store

    def queue(self, code: str) -> ResearchJob:
        now = datetime.now().astimezone()
        job = ResearchJob(
            job_id=uuid4().hex,
            code=str(code),
            status="queued",
            stage="snapshot",
            progress=0,
            created_at=now,
            updated_at=now,
        )
        self.store.save_job(job)
        return job

    def _update(self, job: ResearchJob, **updates) -> ResearchJob:
        updates["updated_at"] = datetime.now().astimezone()
        updated = job.model_copy(update=updates)
        self.store.save_job(updated)
        return updated

    async def _add_external_facts(self, snapshot):
        news, events, macro = await asyncio.gather(
            asyncio.to_thread(search_news, snapshot.code, snapshot.name, 20),
            asyncio.to_thread(get_stock_events, snapshot.code),
            asyncio.to_thread(get_macro_snapshot),
        )
        now = datetime.now().astimezone()
        sources = list(snapshot.sources)
        combined_events = [*_json_facts(news), *_json_facts(events)]
        macro = _json_facts(macro)
        if not combined_events and not macro:
            return snapshot
        if combined_events:
            sources.append(
                SourceStamp(
                    name=(
                        "news_events:mainstream_financial_media:"
                        "akshare_stock_news_and_events"
                    ),
                    as_of=now.date().isoformat(),
                    fetched_at=now,
                )
            )
        if macro:
            sources.append(
                SourceStamp(
                    name="industry_macro:structured_market_data:akshare_macro",
                    as_of=now.date().isoformat(),
                    fetched_at=now,
                )
            )
        return snapshot.model_copy(
            update={
                "news_events": combined_events,
                "industry_macro": macro or snapshot.industry_macro,
                "sources": sources,
                "captured_at": now,
            }
        )

    async def run(
        self,
        code: str,
        risk_profile: str = "balanced",
        *,
        job_id: str | None = None,
    ) -> ResearchJob:
        job = self.store.get_job(job_id) if job_id else None
        if job is None:
            job = self.queue(code)
        job = self._update(job, status="running", stage="snapshot", progress=STAGES["snapshot"])

        try:
            snapshot = await self.provider.build_snapshot(code, risk_profile)
            snapshot = await self._add_external_facts(snapshot)

            job = self._update(
                job, stage="quality_gate", progress=STAGES["quality_gate"]
            )
            gate = snapshot.evaluate_quality()
            if set(gate.blocked_horizons) == {"short", "medium", "long"}:
                return self._update(
                    job,
                    status="blocked",
                    stage="quality_gate",
                    error="数据质量门槛未通过",
                )

            job = self._update(job, stage="z_ge", progress=STAGES["z_ge"])
            frame = prepare_zg_frame(pd.DataFrame(snapshot.kline))
            bundle = build_zg_bundle(
                snapshot.code,
                frame,
                screener_results=run_screeners(snapshot.code, frame),
            )
            signals = [ZgSignal.model_validate(item) for item in bundle["signals"]]

            job = self._update(
                job, stage="analyzers", progress=STAGES["analyzers"]
            )
            analyzer_results = await run_analyzers(snapshot, signals)
            failed = [result for result in analyzer_results if result.failed]
            critical_failed = any(
                result.dimension in {"technical", "fundamental"} for result in failed
            )
            if critical_failed or len(failed) >= 2:
                return self._update(
                    job,
                    status="blocked",
                    stage="analyzers",
                    error="关键分析器失败，明确建议已暂停",
                )

            job = self._update(job, stage="decision", progress=STAGES["decision"])
            report = await synthesize_report(snapshot, gate, signals, analyzer_results)
            now = datetime.now().astimezone()
            snapshot_json = snapshot.model_dump_json(exclude={"captured_at"})
            snapshot_hash = hashlib.sha256(snapshot_json.encode("utf-8")).hexdigest()
            data_as_of = str(snapshot.kline[-1].get("date") or "")
            financial_as_of = str(snapshot.fundamentals.get("as_of") or "")
            report = report.model_copy(
                update={
                    "report_id": uuid4().hex,
                    "code": snapshot.code,
                    "name": snapshot.name,
                    "generated_at": now,
                    "data_as_of": data_as_of,
                    "financial_as_of": financial_as_of,
                    "snapshot_hash": snapshot_hash,
                    "quality_gate": gate,
                    "z_ge_signals": signals,
                    "sources": list(snapshot.sources),
                    "expires_at": {
                        "short": now + timedelta(days=1),
                        "medium": now + timedelta(days=7),
                        "long": now + timedelta(days=30),
                    },
                }
            )

            job = self._update(job, stage="persist", progress=STAGES["persist"])
            self.store.save_report(report)
            return self._update(
                job,
                status="complete",
                stage="complete",
                progress=STAGES["complete"],
                report_id=report.report_id,
                error="",
            )
        except DecisionValidationError:
            logger.exception("Research decision validation failed for %s", code)
            return self._update(
                job,
                status="failed",
                error="综合研判未通过严格格式校验",
            )
        except Exception:
            logger.exception("Research job failed for %s", code)
            return self._update(job, status="failed", error="分析任务失败")

    def get_current_report(self, code: str) -> ResearchReport | None:
        report = self.store.get_current_report(code)
        if report is None:
            return None
        if not hasattr(self.provider, "load_kline"):
            return report
        try:
            kline = self.provider.load_kline(code)
            fundamentals = self.provider.load_fundamentals(code)
            if not kline:
                return report
            status, reason = evaluate_lifecycle(
                report,
                current_price=float(kline[-1]["close"]),
                latest_financial_as_of=str(fundamentals.get("as_of") or ""),
                has_major_event=False,
                zg_reversed=False,
            )
            if status != report.status or reason != report.invalidation_reason:
                self.store.set_report_status(report.report_id, status, reason)
                return report.model_copy(
                    update={"status": status, "invalidation_reason": reason}
                )
        except Exception:
            logger.exception("Research lifecycle check failed for %s", code)
        return report
