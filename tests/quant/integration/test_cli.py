from __future__ import annotations

import json
from datetime import date
from pathlib import Path

import pytest

import core.quant.cli as cli_module
from core.quant.errors import QuantError


class FakeService:
    def __init__(self) -> None:
        self.calls: list[tuple] = []
        self._sync_result: dict = {"data_version": "20260107"}
        self._sync_error: Exception | None = None
        self._run_id = "run-0001"

    def initialize_data(self):
        self.calls.append(("initialize_data",))
        return {"ok": True}

    def sync_data(self, start=None, end=None):
        self.calls.append(("sync_data", start, end))
        if self._sync_error is not None:
            raise self._sync_error
        return dict(self._sync_result)

    def audit_data(self, start, end):
        self.calls.append(("audit_data", start, end))
        return {"data_version": "20260107", "bars": 3, "blockers": []}

    def sync_industry_data(self, src="SW2021", level="L1"):
        self.calls.append(("sync_industry_data", src, level))
        return {"src": src, "level": level, "status": "done"}

    def build_context(self, start, end, force=False):
        self.calls.append(("build_context", start, end, force))
        return {
            "data_signature": "abc123",
            "market_rows_written": 2,
            "industry_rows_written": 3,
            "elapsed_seconds": 0.01,
            "quality_warnings": [],
        }

    def research_context(
        self, strategy_path, start, end, output, bootstrap_samples=1000, seed=7
    ):
        self.calls.append(
            (
                "research_context",
                strategy_path,
                start,
                end,
                output,
                bootstrap_samples,
                seed,
            )
        )
        return {"status": "done", "output": str(output)}

    def submit_backtest(self, strategy_path, start, end):
        self.calls.append(("submit_backtest", strategy_path, start, end))
        return self._run_id

    def execute_backtest(self, run_id, strategy_path, start, end):
        self.calls.append(("execute_backtest", run_id, strategy_path, start, end))

    def submit_stock_optimization(self, ts_code, search_path, start, end):
        self.calls.append(("submit_opt", ts_code, search_path, start, end))
        return self._run_id

    def execute_stock_optimization(self, run_id, ts_code, search_path, start, end):
        self.calls.append(("execute_opt", run_id, ts_code, search_path, start, end))

    def run_status(self, run_id):
        self.calls.append(("run_status", run_id))
        return {"run_id": run_id, "status": "done"}

    def run_report(self, run_id):
        self.calls.append(("run_report", run_id))
        return {"run_id": run_id, "metrics": {"total_return": 0.1}}


@pytest.fixture()
def fake_service() -> FakeService:
    return FakeService()


@pytest.fixture()
def run_cli(monkeypatch, fake_service: FakeService, capsys):
    def _run(argv: list[str]) -> int:
        monkeypatch.setattr(
            cli_module, "_make_service", lambda args: fake_service
        )
        code = cli_module.main(argv)
        captured = capsys.readouterr()
        return code, captured.out, captured.err

    return _run


def test_data_init_prints_json(run_cli, fake_service: FakeService) -> None:
    code, out, err = run_cli(["data", "init", "--db", "x.duckdb"])

    assert code == 0
    assert json.loads(out)["ok"] is True
    assert err == ""


def test_data_backfill_parses_dates(run_cli, fake_service: FakeService) -> None:
    code, out, err = run_cli(
        ["data", "backfill", "--start", "20260101", "--end", "20260107"]
    )

    assert code == 0
    assert fake_service.calls[0] == (
        "sync_data",
        date(2026, 1, 1),
        date(2026, 1, 7),
    )
    assert json.loads(out)["data_version"] == "20260107"


def test_data_sync_without_start(run_cli, fake_service: FakeService) -> None:
    run_cli(["data", "sync", "--end", "20260107"])

    assert fake_service.calls[0][0] == "sync_data"
    assert fake_service.calls[0][1] is None
    assert fake_service.calls[0][2] == date(2026, 1, 7)


def test_data_audit(run_cli, fake_service: FakeService) -> None:
    code, out, _ = run_cli(["data", "audit", "--start", "20260101", "--end", "20260107"])

    assert code == 0
    assert fake_service.calls[0][0] == "audit_data"
    assert json.loads(out)["bars"] == 3


def test_data_sync_industry(run_cli, fake_service: FakeService) -> None:
    code, out, err = run_cli(
        ["data", "sync-industry", "--src", "SW2021", "--level", "L1"]
    )

    assert code == 0
    assert err == ""
    assert fake_service.calls[0] == ("sync_industry_data", "SW2021", "L1")
    assert json.loads(out)["status"] == "done"


def test_build_context_top_level_command_parses_dates_and_force(
    run_cli, fake_service: FakeService
) -> None:
    code, out, err = run_cli(
        ["build-context", "--start", "20160101", "--end", "20260827", "--force"]
    )

    assert code == 0
    assert err == ""
    assert fake_service.calls[0] == (
        "build_context",
        date(2016, 1, 1),
        date(2026, 8, 27),
        True,
    )
    payload = json.loads(out)
    assert payload["data_signature"] == "abc123"
    assert payload["market_rows_written"] == 2


def test_research_context_command_accepts_iso_and_compact_dates(
    run_cli, fake_service: FakeService, tmp_path: Path
) -> None:
    output = tmp_path / "context-study"
    code, out, err = run_cli(
        [
            "research-context",
            "--strategy",
            "config/quant/strategies/double_up_five_only_v1.json",
            "--start",
            "2016-01-01",
            "--end",
            "20240830",
            "--output",
            str(output),
            "--bootstrap-samples",
            "23",
            "--seed",
            "9",
        ]
    )

    assert code == 0
    assert err == ""
    assert fake_service.calls[0] == (
        "research_context",
        Path("config/quant/strategies/double_up_five_only_v1.json"),
        date(2016, 1, 1),
        date(2024, 8, 30),
        output,
        23,
        9,
    )
    assert json.loads(out)["status"] == "done"


def test_backtest_run_returns_status(run_cli, fake_service: FakeService, tmp_path) -> None:
    strategy = tmp_path / "s.json"
    strategy.write_text("{}", encoding="utf-8")

    code, out, _ = run_cli(
        [
            "backtest",
            "run",
            "--strategy",
            str(strategy),
            "--start",
            "20260101",
            "--end",
            "20260107",
        ]
    )

    assert code == 0
    payload = json.loads(out)
    assert payload["run_id"] == "run-0001"
    assert payload["status"] == "done"
    assert any(call[0] == "submit_backtest" for call in fake_service.calls)
    assert any(call[0] == "execute_backtest" for call in fake_service.calls)


def test_optimize_stock(run_cli, fake_service: FakeService, tmp_path) -> None:
    search = tmp_path / "search.json"
    search.write_text("{}", encoding="utf-8")

    code, out, _ = run_cli(
        [
            "optimize",
            "stock",
            "--code",
            "600519.SH",
            "--strategy-space",
            str(search),
            "--start",
            "20260101",
            "--end",
            "20260107",
        ]
    )

    assert code == 0
    assert json.loads(out)["status"] == "done"
    assert any(call[0] == "execute_opt" for call in fake_service.calls)


def test_experiment_show(run_cli, fake_service: FakeService) -> None:
    code, out, _ = run_cli(["experiment", "show", "--run-id", "run-0001"])

    assert code == 0
    assert json.loads(out)["metrics"]["total_return"] == 0.1


def test_quant_error_exits_2_with_stderr_summary(
    run_cli, fake_service: FakeService
) -> None:
    fake_service._sync_error = QuantError("tushare daily failed: 抱歉，权限不足")

    code, out, err = run_cli(
        ["data", "backfill", "--start", "20260101", "--end", "20260107"]
    )

    assert code == 2
    assert out == ""
    assert "权限不足" in err


def test_unexpected_error_exits_1(run_cli, fake_service: FakeService) -> None:
    fake_service._sync_error = RuntimeError("boom")

    code, out, err = run_cli(
        ["data", "backfill", "--start", "20260101", "--end", "20260107"]
    )

    assert code == 1
    assert out == ""
    assert err


def test_cli_error_summary_never_contains_token(
    run_cli, fake_service: FakeService, monkeypatch
) -> None:
    fake_service._sync_error = QuantError("sync failed")
    monkeypatch.setenv("TUSHARE_TOKEN", "CLI-SECRET-TOKEN")

    _, out, err = run_cli(
        ["data", "backfill", "--start", "20260101", "--end", "20260107"]
    )

    assert "CLI-SECRET-TOKEN" not in out
    assert "CLI-SECRET-TOKEN" not in err


def test_invalid_date_exits_2(run_cli, fake_service: FakeService) -> None:
    code, out, err = run_cli(
        ["data", "backfill", "--start", "notadate", "--end", "20260107"]
    )

    assert code == 2
    assert err
