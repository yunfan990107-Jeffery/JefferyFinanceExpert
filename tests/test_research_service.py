import asyncio
from dataclasses import dataclass

from research_report_samples import make_report
from research_snapshot_samples import make_snapshot


@dataclass
class FakeProvider:
    kline: list

    async def build_snapshot(self, code, risk_profile="balanced"):
        return make_snapshot(kline=self.kline, risk_profile=risk_profile)


def test_service_stops_before_llm_when_quality_fails(tmp_path, monkeypatch):
    from core.research_service import ResearchService
    from core.research_store import ResearchStore

    called = False

    async def forbidden(*_args, **_kwargs):
        nonlocal called
        called = True

    monkeypatch.setattr("core.research_service.run_analyzers", forbidden)
    monkeypatch.setattr("core.research_service.search_news", lambda *_args: [])
    monkeypatch.setattr("core.research_service.get_stock_events", lambda *_args: [])
    monkeypatch.setattr("core.research_service.get_macro_snapshot", lambda: {})
    service = ResearchService(FakeProvider(kline=[]), ResearchStore(tmp_path / "r.sqlite"))

    job = asyncio.run(service.run("600000"))

    assert called is False
    assert job.status == "blocked"
    assert service.store.get_job(job.job_id).stage == "quality_gate"


def test_service_records_stage_progress(tmp_path, monkeypatch):
    from core.research_service import ResearchService
    from core.research_store import ResearchStore

    valid_report = make_report()

    async def fake_analyzers(*_args, **_kwargs):
        return []

    async def fake_synthesis(*_args, **_kwargs):
        return valid_report.model_copy(deep=True)

    monkeypatch.setattr("core.research_service.run_analyzers", fake_analyzers)
    monkeypatch.setattr("core.research_service.synthesize_report", fake_synthesis)
    monkeypatch.setattr("core.research_service.search_news", lambda *_args: [])
    monkeypatch.setattr("core.research_service.get_stock_events", lambda *_args: [])
    monkeypatch.setattr("core.research_service.get_macro_snapshot", lambda: {})
    service = ResearchService(
        FakeProvider(kline=make_snapshot().kline),
        ResearchStore(tmp_path / "r.sqlite"),
    )

    job = asyncio.run(service.run("600000"))

    assert job.status == "complete"
    assert job.progress == 100
    assert service.store.get_report(job.report_id) is not None


def test_service_blocks_when_critical_analyzer_fails(tmp_path, monkeypatch):
    from core.research_models import AnalyzerResult
    from core.research_service import ResearchService
    from core.research_store import ResearchStore

    async def failed_analyzers(*_args, **_kwargs):
        return [
            AnalyzerResult(
                dimension="technical",
                score=0,
                summary="失败",
                evidence=[],
                risks=[],
                details="",
                failed=True,
                error="ANALYZER_INVALID_OUTPUT",
            )
        ]

    monkeypatch.setattr("core.research_service.run_analyzers", failed_analyzers)
    monkeypatch.setattr("core.research_service.search_news", lambda *_args: [])
    monkeypatch.setattr("core.research_service.get_stock_events", lambda *_args: [])
    monkeypatch.setattr("core.research_service.get_macro_snapshot", lambda: {})
    service = ResearchService(
        FakeProvider(kline=make_snapshot().kline),
        ResearchStore(tmp_path / "r.sqlite"),
    )

    job = asyncio.run(service.run("600000"))

    assert job.status == "blocked"
    assert "分析器" in job.error
