from __future__ import annotations

from datetime import date

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import api.quant as quant_api
from core.quant.errors import QuantError


class FakeService:
    """API 测试专用服务替身：记录调用、同步完成、无网络无数据库。"""

    def __init__(self) -> None:
        self.calls: list[tuple] = []
        self.runs: dict[str, dict] = {}
        self._fail_on: str | None = None

    def data_status(self):
        self.calls.append(("data_status",))
        return {"data_version": "20260107", "db_path": "/tmp/x.duckdb", "has_token": False}

    def submit_backtest(self, strategy_path, start, end):
        self.calls.append(("submit_backtest", str(strategy_path), start, end))
        run_id = f"run-{len(self.runs) + 1}"
        self.runs[run_id] = {"status": "queued"}
        return run_id

    def execute_backtest(self, run_id, strategy_path, start, end):
        self.calls.append(("execute_backtest", run_id))
        if self._fail_on == "execute_backtest":
            # 真实 service 在 execute 内捕获全部异常并标记 failed。
            self.runs[run_id] = {"status": "failed"}
            return
        self.runs[run_id] = {"status": "done"}

    def submit_stock_optimization(self, ts_code, search_path, start, end):
        self.calls.append(("submit_opt", ts_code, str(search_path), start, end))
        run_id = f"opt-{len(self.runs) + 1}"
        self.runs[run_id] = {"status": "queued"}
        return run_id

    def execute_stock_optimization(self, run_id, ts_code, search_path, start, end):
        self.calls.append(("execute_opt", run_id))
        if self._fail_on == "execute_opt":
            self.runs[run_id] = {"status": "failed"}
            return
        self.runs[run_id] = {"status": "done"}

    def run_status(self, run_id):
        self.calls.append(("run_status", run_id))
        if run_id not in self.runs:
            return {"run_id": run_id, "status": "unknown"}
        return {"run_id": run_id, "status": self.runs[run_id]["status"]}

    def run_report(self, run_id):
        self.calls.append(("run_report", run_id))
        if run_id not in self.runs:
            raise QuantError(f"report not found for run {run_id}")
        return {"run_id": run_id, "metrics": {"total_return": 0.1}}


@pytest.fixture()
def fake_service() -> FakeService:
    return FakeService()


@pytest.fixture()
def client(fake_service: FakeService, monkeypatch) -> TestClient:
    quant_api.set_service(fake_service)
    monkeypatch.setattr(
        quant_api, "_launch_background", lambda fn, *args: fn(*args)
    )
    app = FastAPI()
    app.include_router(quant_api.router)
    return TestClient(app)


def test_data_status(client: TestClient, fake_service: FakeService) -> None:
    response = client.get("/api/quant/data/status")

    assert response.status_code == 200
    assert response.json()["data_version"] == "20260107"
    assert "has_token" in response.json()


def test_submit_backtest_returns_202_and_run_id(
    client: TestClient, fake_service: FakeService
) -> None:
    response = client.post(
        "/api/quant/backtests",
        json={
            "strategy_path": "config/quant/strategies/zg_combo_v1.json",
            "start": "20260101",
            "end": "20260107",
        },
    )

    assert response.status_code == 202
    run_id = response.json()["run_id"]
    assert run_id
    # 同步替身下，任务已执行完成。
    assert fake_service.runs[run_id]["status"] == "done"


def test_get_backtest_status(client: TestClient) -> None:
    submitted = client.post(
        "/api/quant/backtests",
        json={
            "strategy_path": "s.json",
            "start": "20260101",
            "end": "20260107",
        },
    ).json()
    run_id = submitted["run_id"]

    response = client.get(f"/api/quant/backtests/{run_id}")

    assert response.status_code == 200
    assert response.json()["status"] == "done"


def test_get_backtest_status_unknown_run(client: TestClient) -> None:
    response = client.get("/api/quant/backtests/not-a-run")

    assert response.status_code == 200
    assert response.json()["status"] == "unknown"


def test_get_backtest_report(client: TestClient) -> None:
    submitted = client.post(
        "/api/quant/backtests",
        json={
            "strategy_path": "s.json",
            "start": "20260101",
            "end": "20260107",
        },
    ).json()

    response = client.get(f"/api/quant/backtests/{submitted['run_id']}/report")

    assert response.status_code == 200
    assert response.json()["metrics"]["total_return"] == 0.1


def test_get_report_missing_is_404(client: TestClient) -> None:
    response = client.get("/api/quant/backtests/not-a-run/report")

    assert response.status_code == 404


def test_submit_optimization_returns_202(
    client: TestClient, fake_service: FakeService
) -> None:
    response = client.post(
        "/api/quant/optimizations/stocks/600519.SH",
        json={
            "search_path": "config/quant/strategies/search.json",
            "start": "20260101",
            "end": "20260107",
        },
    )

    assert response.status_code == 202
    assert response.json()["run_id"]
    assert any(call[0] == "submit_opt" for call in fake_service.calls)
    assert any(call[0] == "execute_opt" for call in fake_service.calls)


def test_get_optimization_status(client: TestClient) -> None:
    submitted = client.post(
        "/api/quant/optimizations/stocks/600519.SH",
        json={"search_path": "s.json", "start": "20260101", "end": "20260107"},
    ).json()

    response = client.get(f"/api/quant/optimizations/{submitted['run_id']}")

    assert response.status_code == 200
    assert response.json()["status"] == "done"


def test_execute_failure_marks_failed_and_status_visible(
    client: TestClient, fake_service: FakeService
) -> None:
    fake_service._fail_on = "execute_backtest"

    submitted = client.post(
        "/api/quant/backtests",
        json={
            "strategy_path": "s.json",
            "start": "20260101",
            "end": "20260107",
        },
    ).json()
    run_id = submitted["run_id"]

    assert fake_service.runs[run_id]["status"] == "failed"
    response = client.get(f"/api/quant/backtests/{run_id}")
    assert response.json()["status"] == "failed"


def test_router_can_mount_independently(fake_service: FakeService) -> None:
    """Router 不导入 api.main，可独立挂载到任意 app 并直接服务请求。"""
    quant_api.set_service(fake_service)
    assert not hasattr(quant_api, "app")
    app = FastAPI(title="standalone")
    app.include_router(quant_api.router)

    response = TestClient(app).get("/api/quant/data/status")

    assert response.status_code == 200
    assert response.json()["data_version"] == "20260107"


def test_request_validation_rejects_bad_date(client: TestClient) -> None:
    response = client.post(
        "/api/quant/backtests",
        json={
            "strategy_path": "s.json",
            "start": "2026-99-99",
            "end": "20260107",
        },
    )

    assert response.status_code == 422
