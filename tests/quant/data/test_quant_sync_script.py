from __future__ import annotations

from datetime import date

from scripts import quant_sync


def test_moneyflow_command_dispatches_requested_range(monkeypatch) -> None:
    calls = []

    class FakeService:
        def sync_moneyflow(self, start, end, progress=None):
            calls.append((start, end))

    monkeypatch.setattr(quant_sync, "_service", lambda _db: FakeService())

    result = quant_sync.main(
        [
            "moneyflow",
            "--db", "unused.duckdb",
            "--start", "20260105",
            "--end", "20260107",
        ]
    )

    assert result == 0
    assert calls == [(date(2026, 1, 5), date(2026, 1, 7))]


def test_financial_indicator_command_dispatches_requested_range(monkeypatch) -> None:
    calls = []

    class FakeService:
        def sync_financial_indicators(self, start, end, progress=None):
            calls.append((start, end))

    monkeypatch.setattr(quant_sync, "_service", lambda _db: FakeService())

    result = quant_sync.main(
        [
            "financial-indicators",
            "--db", "unused.duckdb",
            "--start", "20150101",
            "--end", "20260827",
        ]
    )

    assert result == 0
    assert calls == [(date(2015, 1, 1), date(2026, 8, 27))]


def test_financial_announcements_command_dispatches_announcement_window(monkeypatch) -> None:
    calls = []

    class FakeService:
        def sync_financial_announcements(self, start, end, progress=None):
            calls.append((start, end))

    monkeypatch.setattr(quant_sync, "_service", lambda _db: FakeService())
    result = quant_sync.main(
        [
            "financial-announcements",
            "--db", "unused.duckdb",
            "--start", "20260828",
            "--end", "20260928",
        ]
    )
    assert result == 0
    assert calls == [(date(2026, 8, 28), date(2026, 9, 28))]


def test_daily_valuation_command_dispatches_requested_range(monkeypatch) -> None:
    calls = []

    class FakeService:
        def sync_daily_valuation(self, start, end, progress=None):
            calls.append((start, end))

    monkeypatch.setattr(quant_sync, "_service", lambda _db: FakeService())
    result = quant_sync.main(
        ["valuation", "--db", "unused.duckdb", "--start", "20260105", "--end", "20260107"]
    )

    assert result == 0
    assert calls == [(date(2026, 1, 5), date(2026, 1, 7))]


def test_forecast_command_dispatches_requested_range(monkeypatch) -> None:
    calls = []

    class FakeService:
        def sync_forecasts(self, start, end, progress=None):
            calls.append((start, end))

    monkeypatch.setattr(quant_sync, "_service", lambda _db: FakeService())
    result = quant_sync.main(
        ["forecasts", "--db", "unused.duckdb", "--start", "20160101", "--end", "20260827"]
    )
    assert result == 0
    assert calls == [(date(2016, 1, 1), date(2026, 8, 27))]
