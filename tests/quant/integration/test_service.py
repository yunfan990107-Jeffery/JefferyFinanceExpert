from __future__ import annotations

import datetime as dt
from dataclasses import dataclass, field
from datetime import date
from typing import Any, Mapping, Sequence

import pandas as pd
import pytest

from core.quant.analytics.experiments import InMemoryExperimentStore
from core.quant.config import QuantSettings
from core.quant.errors import DataQualityError, QuantError
from core.quant.service import QuantService


def _make_settings(tmp_path, token: str | None = "TEST-TOKEN") -> QuantSettings:
    return QuantSettings(
        db_path=tmp_path / "quant.duckdb",
        runs_path=tmp_path / "runs",
        tushare_token=token,
        calls_per_minute=180,
    )


def test_settings_repr_and_logs_hide_token() -> None:
    settings = QuantSettings(
        db_path=dt.datetime.now().strftime("x") and __import__("pathlib").Path("x"),
        runs_path=__import__("pathlib").Path("y"),
        tushare_token="SECRET-TOKEN-123",
    )

    text = repr(settings)

    assert "SECRET-TOKEN-123" not in text
    assert "db_path" in text


def test_settings_from_env_reads_token_and_defaults(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("TUSHARE_TOKEN", "ENV-SECRET")
    monkeypatch.delenv("QUANT_DB_PATH", raising=False)
    monkeypatch.delenv("QUANT_RUNS_PATH", raising=False)

    settings = QuantSettings.from_env()

    assert settings.tushare_token == "ENV-SECRET"
    assert settings.db_path.name == "quant.duckdb"
    assert settings.runs_path.name == "runs"


def test_settings_from_env_missing_token_is_none(monkeypatch) -> None:
    monkeypatch.delenv("TUSHARE_TOKEN", raising=False)

    settings = QuantSettings.from_env()

    assert settings.tushare_token is None


@dataclass
class FakeRepository:
    """Minimal repository double for service failure-path tests."""

    bars_error: Exception | None = None
    version: str = "20260107"
    bars: pd.DataFrame = field(default_factory=pd.DataFrame)
    store: InMemoryExperimentStore = field(default_factory=InMemoryExperimentStore)
    data_version_calls: int = 0

    def data_version(self) -> str:
        self.data_version_calls += 1
        return self.version

    def load_standard_bars(
        self, start: date, end: date, ts_codes: Sequence[str] | None = None
    ) -> pd.DataFrame:
        if self.bars_error is not None:
            raise self.bars_error
        return self.bars

    def load_corporate_actions(self, start: date, end: date) -> pd.DataFrame:
        return pd.DataFrame()

    # ExperimentStore 协议转委托。
    def begin_run(self, metadata: Mapping[str, Any]) -> str:
        return self.store.begin_run(metadata)

    def save_trades(self, run_id: str, rows: Sequence[Mapping[str, Any]]) -> None:
        self.store.save_trades(run_id, rows)

    def save_equity(self, run_id: str, rows: Sequence[Mapping[str, Any]]) -> None:
        self.store.save_equity(run_id, rows)

    def save_metrics(self, run_id: str, metrics: Mapping[str, float]) -> None:
        self.store.save_metrics(run_id, metrics)

    def finish_run(self, run_id: str, status: str, error: str | None = None) -> None:
        self.store.finish_run(run_id, status, error)


@pytest.fixture()
def settings(tmp_path) -> QuantSettings:
    return _make_settings(tmp_path)


@pytest.fixture()
def fake_repo() -> FakeRepository:
    return FakeRepository()


def _service(settings: QuantSettings, repository: FakeRepository) -> QuantService:
    return QuantService(settings=settings, repository=repository)


def test_submit_backtest_creates_queued_run(
    settings: QuantSettings, fake_repo: FakeRepository, tmp_path
) -> None:
    strategy_file = tmp_path / "s.json"
    strategy_file.write_text(
        '{"strategy_id": "x", "version": "1.0.0", "universe": "current_mainboard_non_st", '
        '"factors": [{"name": "price.ma", "version": "1.0.0"}], '
        '"entry": {"field": "price.ma.ma", "op": "gt", "value": 0}}',
        encoding="utf-8",
    )
    service = _service(settings, fake_repo)

    run_id = service.submit_backtest(strategy_file, date(2026, 1, 5), date(2026, 1, 7))

    assert run_id
    status = service.run_status(run_id)
    assert status["status"] == "queued"
    assert status["run_id"] == run_id


def test_execute_marks_failed_when_quality_blocker(
    settings: QuantSettings, fake_repo: FakeRepository, tmp_path
) -> None:
    fake_repo.bars_error = DataQualityError("blocking data quality issues: invalid_ohlc")
    strategy_file = tmp_path / "s.json"
    strategy_file.write_text(
        '{"strategy_id": "x", "version": "1.0.0", "universe": "current_mainboard_non_st", '
        '"factors": [{"name": "price.ma", "version": "1.0.0"}], '
        '"entry": {"field": "price.ma.ma", "op": "gt", "value": 0}}',
        encoding="utf-8",
    )
    service = _service(settings, fake_repo)

    run_id = service.submit_backtest(strategy_file, date(2026, 1, 5), date(2026, 1, 7))
    service.execute_backtest(run_id, strategy_file, date(2026, 1, 5), date(2026, 1, 7))

    status = service.run_status(run_id)
    assert status["status"] == "failed"
    assert "invalid_ohlc" in status["error"]
    # 失败运行不落任何成功产物。
    assert run_id not in fake_repo.store.metrics


def test_execute_marks_failed_on_unexpected_error(
    settings: QuantSettings, fake_repo: FakeRepository, tmp_path
) -> None:
    strategy_file = tmp_path / "missing.json"
    service = _service(settings, fake_repo)

    run_id = service.submit_backtest(strategy_file, date(2026, 1, 5), date(2026, 1, 7))
    service.execute_backtest(run_id, strategy_file, date(2026, 1, 5), date(2026, 1, 7))

    status = service.run_status(run_id)
    assert status["status"] == "failed"
    assert run_id not in fake_repo.store.metrics


def test_run_status_for_unknown_run(settings: QuantSettings, fake_repo: FakeRepository) -> None:
    service = _service(settings, fake_repo)

    status = service.run_status("nope")

    assert status["run_id"] == "nope"
    assert status["status"] == "unknown"


def test_execute_never_writes_success_report_on_failure(
    settings: QuantSettings, fake_repo: FakeRepository, tmp_path
) -> None:
    fake_repo.bars_error = QuantError("simulated infra failure")
    strategy_file = tmp_path / "s.json"
    strategy_file.write_text(
        '{"strategy_id": "x", "version": "1.0.0", "universe": "current_mainboard_non_st", '
        '"factors": [{"name": "price.ma", "version": "1.0.0"}], '
        '"entry": {"field": "price.ma.ma", "op": "gt", "value": 0}}',
        encoding="utf-8",
    )
    service = _service(settings, fake_repo)

    run_id = service.submit_backtest(strategy_file, date(2026, 1, 5), date(2026, 1, 7))
    service.execute_backtest(run_id, strategy_file, date(2026, 1, 5), date(2026, 1, 7))

    assert service.run_status(run_id)["status"] == "failed"
    report_path = settings.runs_path / f"{run_id}.json"
    assert not report_path.exists()


def test_execute_rejects_same_close_research_strategy(
    settings: QuantSettings, fake_repo: FakeRepository, tmp_path
) -> None:
    strategy_file = tmp_path / "legacy-same-close.json"
    strategy_file.write_text(
        '{"strategy_id": "legacy", "version": "1.0.0", '
        '"universe": "current_mainboard_non_st", '
        '"factors": [{"name": "price.ma", "version": "1.0.0"}], '
        '"entry": {"field": "price.ma.ma", "op": "gt", "value": 0}, '
        '"execution": {"signal_at": "close", "fill_at": "same_close"}}',
        encoding="utf-8",
    )
    service = _service(settings, fake_repo)

    run_id = service.submit_backtest(
        strategy_file, date(2026, 1, 5), date(2026, 1, 7)
    )
    service.execute_backtest(
        run_id, strategy_file, date(2026, 1, 5), date(2026, 1, 7)
    )

    status = service.run_status(run_id)
    assert status["status"] == "failed"
    assert "same_close" in status["error"]
    assert "前视" in status["error"]


def test_execute_rejects_same_close_entry_override(
    settings: QuantSettings, fake_repo: FakeRepository, tmp_path
) -> None:
    strategy_file = tmp_path / "same-close-entry.json"
    strategy_file.write_text(
        '{"strategy_id": "mixed", "version": "1.0.0", '
        '"universe": "current_mainboard_non_st", '
        '"factors": [{"name": "price.ma", "version": "1.0.0"}], '
        '"entry": {"field": "price.ma.ma", "op": "gt", "value": 0}, '
        '"execution": {"fill_at": "next_open", '
        '"entry_fill_at": "same_close_with_limit_fallback", '
        '"exit_fill_at": "next_open"}}',
        encoding="utf-8",
    )
    service = _service(settings, fake_repo)

    run_id = service.submit_backtest(
        strategy_file, date(2026, 1, 5), date(2026, 1, 7)
    )
    service.execute_backtest(
        run_id, strategy_file, date(2026, 1, 5), date(2026, 1, 7)
    )

    status = service.run_status(run_id)
    assert status["status"] == "failed"
    assert "same_close" in status["error"]
    assert "前视" in status["error"]
