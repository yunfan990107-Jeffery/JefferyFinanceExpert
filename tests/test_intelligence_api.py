from fastapi.testclient import TestClient

from api import main as api_main
from core.intelligence_store import IntelligenceStore


client = TestClient(api_main.app)


def test_watchlist_api_adds_lists_and_removes_stock(tmp_path, monkeypatch):
    store = IntelligenceStore(tmp_path / "api.sqlite")
    monkeypatch.setattr(api_main, "intelligence_store", store, raising=False)

    added = client.post(
        "/api/intelligence/watchlist", json={"code": "600000", "name": "浦发银行"}
    )
    listed = client.get("/api/intelligence/watchlist")
    removed = client.delete("/api/intelligence/watchlist/600000")

    assert added.status_code == 200
    assert listed.json()["data"][0]["code"] == "600000"
    assert removed.status_code == 200
    assert client.get("/api/intelligence/watchlist").json()["data"] == []


def test_watchlist_api_rejects_invalid_code(tmp_path, monkeypatch):
    store = IntelligenceStore(tmp_path / "api.sqlite")
    monkeypatch.setattr(api_main, "intelligence_store", store, raising=False)

    response = client.post(
        "/api/intelligence/watchlist", json={"code": "ABC", "name": "错误代码"}
    )

    assert response.status_code == 422


def test_intelligence_overview_returns_saved_macro_and_watch_reports(tmp_path, monkeypatch):
    store = IntelligenceStore(tmp_path / "api.sqlite")
    store.add_watch("600000", "浦发银行")
    store.save_report("macro", "global", "m1", {"headline": "宏观结论"}, status="complete")
    store.save_report("watch", "600000", "w1", {"headline": "个股结论"}, status="complete")
    monkeypatch.setattr(api_main, "intelligence_store", store, raising=False)

    response = client.get("/api/intelligence/overview")

    assert response.status_code == 200
    assert response.json()["data"]["macro"]["headline"] == "宏观结论"
    assert response.json()["data"]["watchlist"][0]["report"]["headline"] == "个股结论"


def test_intelligence_update_exposes_progress_and_watch_detail(tmp_path, monkeypatch):
    store = IntelligenceStore(tmp_path / "api.sqlite")
    store.add_watch("600000", "浦发银行")
    store.save_report("watch", "600000", "w1", {"headline": "个股结论"}, status="complete")
    monkeypatch.setattr(api_main, "intelligence_store", store, raising=False)

    class FakeService:
        def queue_refresh(self):
            return {"run_id": "run-1", "status": "queued", "stage": "等待开始", "progress": 0}

        def run_refresh(self, run_id):
            store.create_update_run(run_id)
            store.update_run(run_id, status="complete", stage="完成", progress=100)

    monkeypatch.setattr(api_main, "intelligence_service", FakeService(), raising=False)

    started = client.post("/api/intelligence/update/start")
    status_response = client.get("/api/intelligence/update/run-1")
    detail = client.get("/api/intelligence/watch/600000")

    assert started.status_code == 202
    assert started.json()["data"]["run_id"] == "run-1"
    assert status_response.json()["data"]["progress"] == 100
    assert detail.json()["data"]["report"]["headline"] == "个股结论"
