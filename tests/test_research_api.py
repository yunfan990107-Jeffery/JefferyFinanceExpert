from datetime import datetime

from fastapi.testclient import TestClient

from api.main import app
from core.research_models import ResearchJob

client = TestClient(app)


def make_job(status="queued", error=""):
    now = datetime.now().astimezone()
    return ResearchJob(
        job_id="J1",
        code="600000",
        status=status,
        stage="snapshot",
        progress=0,
        error=error,
        created_at=now,
        updated_at=now,
    )


def test_start_research_returns_job(monkeypatch):
    monkeypatch.setattr("api.main.research_service.queue", lambda code: make_job())

    async def no_op(*_args, **_kwargs):
        return make_job(status="complete")

    monkeypatch.setattr("api.main.research_service.run", no_op)
    response = client.post(
        "/api/research/ai/600000/start", json={"risk_profile": "balanced"}
    )

    assert response.status_code == 202
    assert response.json()["data"] == {"job_id": "J1", "status": "queued"}


def test_job_endpoint_does_not_return_traceback(monkeypatch):
    monkeypatch.setattr(
        "api.main.research_store.get_job",
        lambda _job_id: make_job(status="failed", error="分析失败"),
    )

    response = client.get("/api/research/ai/jobs/J1")

    assert response.status_code == 200
    assert "traceback" not in response.text.lower()
    assert response.json()["data"]["error"] == "分析失败"


def test_current_report_returns_404_when_absent(monkeypatch):
    monkeypatch.setattr(
        "api.main.research_service.get_current_report", lambda _code: None
    )

    response = client.get("/api/research/ai/600000/current")

    assert response.status_code == 404
