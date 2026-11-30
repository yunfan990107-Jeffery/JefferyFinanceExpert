from datetime import datetime

from fastapi.testclient import TestClient

from api.main import app
from core.research_models import ResearchJob

client = TestClient(app)


def test_stock_kline_uses_exchange_dates_to_build_weekly_and_monthly_bars(monkeypatch):
    rows = [
        {"date": "2026-01-29", "open": 10, "high": 12, "low": 9, "close": 11, "volume": 100},
        {"date": "2026-01-30", "open": 11, "high": 13, "low": 8, "close": 12, "volume": 150},
        {"date": "2026-02-02", "open": 12, "high": 14, "low": 11, "close": 13, "volume": 80},
        {"date": "2026-02-06", "open": 13, "high": 16, "low": 12, "close": 14, "volume": 120},
        {"date": "2026-02-09", "open": 15, "high": 17, "low": 14, "close": 16, "volume": 200},
    ]
    from core import market_chart

    monkeypatch.setattr(market_chart, "_read_quant", lambda *args: (
        rows, None, market_chart.TradingCalendar(), None,
    ))
    path = "/api/stock/kline/600000"
    assert client.get(path).json()["data"] == rows
    quote = client.get(path).json()
    assert quote["source"] == "quant.duckdb/raw_daily"
    assert quote["as_of"] == rows[-1]["date"]
    assert quote["adjustment"] == "unadjusted"

    jan = {"date": "2026-01-30", "open": 10, "high": 13, "low": 8, "close": 12, "volume": 250}
    feb = {"date": "2026-02-09", "open": 12, "high": 17, "low": 11, "close": 16, "volume": 400}
    assert client.get(path, params={"period": "month", "days": 2}).json()["data"] == [jan, feb]
    feb_week = {"date": "2026-02-06", "open": 12, "high": 16, "low": 11, "close": 14, "volume": 200}
    assert client.get(path, params={"period": "week", "days": 2}).json()["data"] == [feb_week, rows[-1]]
    assert client.get(path, params={"period": "quarter"}).status_code == 422


def test_health_keeps_website_probe_independent_of_market_status(monkeypatch):
    market = {"source": {"status": "unavailable"}, "sync": {"status": "unknown"}}
    monkeypatch.setattr("api.main.market_chart.market_health", lambda: market)
    health = client.get("/api/health").json()
    assert health["status"] == "ok"
    assert health["market"] == market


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
