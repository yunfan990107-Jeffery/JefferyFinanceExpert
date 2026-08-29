import importlib
import json
from collections import UserDict
from datetime import date, datetime, timezone

import numpy as np
import pandas as pd
import pytest

from core.research_models import ZgSignal


@pytest.fixture
def sample_frame():
    size = 140
    dates = pd.date_range("2026-01-02", periods=size, freq="B")
    baseline = np.linspace(10.0, 16.0, size)
    close = baseline + np.sin(np.arange(size) / 5) * 0.35
    return pd.DataFrame(
        {
            "date": dates,
            "open": close - 0.08,
            "high": close + 0.35,
            "low": close - 0.4,
            "close": close,
            "volume": np.linspace(1_000_000, 1_500_000, size),
            "amount": np.linspace(10_000_000, 18_000_000, size),
        }
    )


def _module():
    return importlib.import_module("core.research_zg")


def test_build_zg_bundle_aligns_chart_series(sample_frame):
    result = _module().build_zg_bundle("600000", sample_frame)

    assert len(result["chart"]["white_line"]) == 140
    assert len(result["chart"]["yellow_line"]) == 140
    assert len(result["chart"]["brick"]) == 140
    assert (
        result["chart"]["white_line"][-1]["time"]
        == result["chart"]["yellow_line"][-1]["time"]
        == result["chart"]["brick"][-1]["time"]
    )


def test_brick_points_have_exact_canonical_fields(sample_frame):
    result = _module().build_zg_bundle("600000", sample_frame)

    assert all(
        set(point)
        == {
            "time",
            "value",
            "is_red",
            "green_to_red",
            "red_to_green",
            "strength",
        }
        for point in result["chart"]["brick"]
    )


def test_all_signals_strictly_validate_and_json_round_trip(sample_frame):
    screener_results = {
        "B1": {"hit": True, "score": 5, "details": "5/6"},
    }

    result = _module().build_zg_bundle(
        "600000", sample_frame, screener_results=screener_results
    )

    assert {signal["name"] for signal in result["signals"]} >= {
        "brick",
        "deep_v",
        "oamv",
        "trend",
        "B1",
    }
    for payload in result["signals"]:
        signal = ZgSignal.model_validate(payload)
        assert signal.name
        assert signal.trigger_rule.strip()
        assert signal.invalidation_condition.strip()
        assert signal.as_of == result["as_of"]
        assert np.isfinite(signal.strength)
        ZgSignal.model_validate_json(signal.model_dump_json())
    json.dumps(result, allow_nan=False)


def test_screener_horizons_match_strategy_timeframes():
    assert _module().SCREENER_HORIZONS == {
        "B1": "short",
        "红砖": "short",
        "B1宽松": "short",
        "B2": "short",
        "单针": "short",
        "双上五": "short",
    }


def test_run_screeners_isolates_each_failure(monkeypatch, caplog):
    module = _module()
    frame = pd.DataFrame({"sentinel": [1]})

    def succeeds(code, received_frame):
        assert code == "600000"
        assert received_frame is frame
        return {"hit": True, "score": 3, "details": "3/3"}

    def fails(code, received_frame):
        assert received_frame is frame
        raise RuntimeError(f"boom for {code}")

    monkeypatch.setattr(module, "SCREENERS", {"B1": succeeds, "B2": fails})

    result = module.run_screeners("600000", frame)

    assert result["B1"] == {"hit": True, "score": 3, "details": "3/3"}
    assert result["B2"] == {
        "hit": False,
        "score": 0,
        "details": "计算失败",
        "error": "SCREENER_FAILED",
    }
    assert "B2" in caplog.text


@pytest.mark.parametrize(
    "bad_result",
    [
        pytest.param({}, id="empty"),
        pytest.param({"score": 3, "details": "3/3"}, id="missing-hit"),
        pytest.param({"hit": True, "details": "3/3"}, id="missing-score"),
        pytest.param({"hit": True, "score": 3}, id="missing-details"),
        pytest.param(
            {"hit": "yes", "score": 3, "details": "3/3"}, id="non-boolean-hit"
        ),
        pytest.param(
            {"hit": True, "score": float("nan"), "details": "3/3"},
            id="non-finite-score",
        ),
        pytest.param(
            {"hit": True, "score": 3, "details": 3}, id="non-string-details"
        ),
        pytest.param(
            {"hit": True, "score": 3, "details": "   "}, id="blank-details"
        ),
        pytest.param(
            {"hit": True, "score": 3, "details": object()}, id="non-json-details"
        ),
        pytest.param(
            UserDict({"hit": True, "score": 3, "details": "3/3"}),
            id="mapping-not-dict",
        ),
    ],
)
def test_run_screeners_isolates_malformed_result(monkeypatch, bad_result):
    module = _module()
    frame = pd.DataFrame({"sentinel": [1]})
    monkeypatch.setattr(
        module, "SCREENERS", {"B1": lambda _code, _frame: bad_result}
    )

    result = module.run_screeners("600000", frame)

    assert result["B1"]["hit"] is False
    assert result["B1"]["score"] == 0
    assert result["B1"]["details"] == "计算失败"
    assert result["B1"]["error"]


def test_run_screeners_passes_one_preloaded_frame_to_every_screener(monkeypatch):
    module = _module()
    frame = pd.DataFrame({"sentinel": [1]})
    received = []

    def screener(code, received_frame):
        received.append((code, received_frame))
        return {"hit": False, "score": 0, "details": "not hit"}

    monkeypatch.setattr(module, "SCREENERS", {"B1": screener, "B2": screener})

    result = module.run_screeners("600000", frame)

    assert set(result) == {"B1", "B2"}
    assert received == [("600000", frame), ("600000", frame)]


@pytest.mark.parametrize(
    "frame",
    [
        pytest.param(pd.DataFrame(), id="empty"),
        pytest.param(
            pd.DataFrame(
                {
                    "date": ["2026-08-05"],
                    "open": [10.0],
                    "low": [9.5],
                    "close": [10.0],
                    "volume": [1000.0],
                }
            ),
            id="missing-high",
        ),
    ],
)
def test_build_zg_bundle_rejects_invalid_frame_shape(frame):
    with pytest.raises(ValueError):
        _module().build_zg_bundle("600000", frame)


def test_missing_amount_only_disables_oamv(sample_frame):
    frame = sample_frame.drop(columns="amount")

    result = _module().build_zg_bundle("600000", frame)

    oamv = next(signal for signal in result["signals"] if signal["name"] == "oamv")
    assert oamv["hit"] is False
    assert oamv["strength"] == 0.0
    assert oamv["values"] == {
        "status": "UNAVAILABLE",
        "reason": "amount_missing",
    }
    assert len(result["chart"]["white_line"]) == len(frame)
    assert len(result["chart"]["brick"]) == len(frame)


@pytest.mark.parametrize("value", [np.nan, np.inf, -np.inf, "not-a-number", None])
def test_invalid_optional_amount_only_disables_oamv(sample_frame, value):
    sample_frame["amount"] = sample_frame["amount"].astype(object)
    sample_frame.loc[10, "amount"] = value

    result = _module().build_zg_bundle("600000", sample_frame)

    oamv = next(signal for signal in result["signals"] if signal["name"] == "oamv")
    assert oamv["hit"] is False
    assert oamv["strength"] == 0.0
    assert oamv["values"] == {
        "status": "UNAVAILABLE",
        "reason": "amount_invalid",
    }
    assert len(result["chart"]["yellow_line"]) == len(sample_frame)


@pytest.mark.parametrize(
    ("status", "expected_hit"),
    [
        ("HEALTHY", True),
        ("CAUTION", False),
        ("NEUTRAL", False),
        ("UNAVAILABLE", False),
    ],
)
def test_oamv_signal_only_hits_for_healthy_status(
    sample_frame, monkeypatch, status, expected_hit
):
    module = _module()
    monkeypatch.setattr(
        module,
        "oamv_status",
        lambda _amount, _close: {"status": status, "allow": True, "cap": 0.6},
    )

    result = module.build_zg_bundle("600000", sample_frame)

    oamv = next(signal for signal in result["signals"] if signal["name"] == "oamv")
    assert oamv["hit"] is expected_hit
    assert oamv["trigger_rule"] == "0AMV状态为HEALTHY"
    assert oamv["invalidation_condition"] == "0AMV状态不再为HEALTHY"


@pytest.mark.parametrize("column", ["open", "high", "low", "close", "volume"])
@pytest.mark.parametrize("value", [np.nan, np.inf, -np.inf])
def test_build_zg_bundle_rejects_non_finite_market_data(
    sample_frame, column, value
):
    sample_frame.loc[10, column] = value

    with pytest.raises(ValueError, match="finite"):
        _module().build_zg_bundle("600000", sample_frame)


def test_build_zg_bundle_rejects_numeric_date(sample_frame):
    sample_frame["date"] = sample_frame["date"].astype(object)
    sample_frame.loc[0, "date"] = 123

    with pytest.raises(ValueError, match="dates"):
        _module().build_zg_bundle("600000", sample_frame)


def test_indicator_leading_nan_is_aligned_as_null(sample_frame, monkeypatch):
    module = _module()
    original = module.white_line

    def with_leading_nan(close):
        values = original(close).copy()
        values.iloc[:3] = np.nan
        return values

    monkeypatch.setattr(module, "white_line", with_leading_nan)

    result = module.build_zg_bundle("600000", sample_frame)

    assert len(result["chart"]["white_line"]) == len(sample_frame)
    assert [point["value"] for point in result["chart"]["white_line"][:3]] == [
        None,
        None,
        None,
    ]
    json.dumps(result, allow_nan=False)


def test_bundle_preserves_legacy_snapshot_fields(sample_frame):
    result = _module().build_zg_bundle("600000", sample_frame)

    assert {
        "code",
        "dual_line",
        "kdj",
        "macd",
        "brick",
        "deep_v",
        "trend",
        "trend_label",
        "chart",
        "signals",
    } <= set(result)


def test_zg_endpoint_loads_once_then_runs_screeners_and_builds(monkeypatch):
    import core.portfolio as portfolio

    monkeypatch.setattr(portfolio, "init_tables", lambda: None)
    api_main = importlib.import_module("api.main")
    calls = []
    frame = pd.DataFrame({"sentinel": range(60)})
    prepared = pd.DataFrame({"prepared": range(60)})
    bundle = {"code": "600000", "chart": {}, "signals": []}

    def fake_load(code):
        calls.append(("load", code))
        return frame

    def fake_prepare(received_frame):
        calls.append(("prepare", received_frame))
        return prepared

    def screener(code, received_frame):
        calls.append(("screen", code, received_frame))
        return {"hit": True, "score": 5, "details": "5/6"}

    def fake_build(code, loaded_frame, *, screener_results):
        calls.append(("build", code, loaded_frame, screener_results))
        return bundle

    research_zg = _module()
    monkeypatch.setattr(research_zg, "SCREENERS", {"B1": screener})
    monkeypatch.setattr(api_main, "_load_zg_frame", fake_load, raising=False)
    monkeypatch.setattr(api_main, "prepare_zg_frame", fake_prepare, raising=False)
    monkeypatch.setattr(api_main, "build_zg_bundle", fake_build, raising=False)

    response = api_main.zg_analysis("600000")

    assert response == {"data": bundle}
    assert calls == [
        ("load", "600000"),
        ("prepare", frame),
        ("screen", "600000", prepared),
        (
            "build",
            "600000",
            prepared,
            {"B1": {"hit": True, "score": 5, "details": "5/6"}},
        ),
    ]


def test_prepare_zg_frame_is_sorted_and_reusable(sample_frame):
    module = _module()
    shuffled = sample_frame.sample(frac=1, random_state=11).reset_index(drop=True)

    prepared = module.prepare_zg_frame(shuffled)
    validated, reason = module._validated_frame(prepared)

    assert prepared["date"].is_monotonic_increasing
    assert validated is prepared
    assert reason is None


def test_production_screeners_accept_shared_frame_without_loading(
    sample_frame, monkeypatch
):
    from core import zg_screen

    monkeypatch.setattr(
        zg_screen,
        "_load_klines",
        lambda *_args, **_kwargs: pytest.fail("shared frame must avoid DB load"),
    )

    result = _module().run_screeners("600000", sample_frame)

    assert set(result) == set(zg_screen.SCREENERS)
    assert all(item["details"] != "计算失败" for item in result.values())


@pytest.mark.parametrize(
    "name", ["B1", "红砖", "B1宽松", "B2", "单针", "双上五"]
)
def test_legacy_screener_call_still_loads_by_code(name, sample_frame, monkeypatch):
    from core import zg_screen

    calls = []

    def fake_load(code, days=300):
        calls.append((code, days))
        return sample_frame.copy()

    monkeypatch.setattr(zg_screen, "_load_klines", fake_load)

    result = zg_screen.SCREENERS[name]("600000")

    assert calls and calls[0][0] == "600000"
    assert set(result) >= {"hit", "score", "details"}


def test_legacy_kline_loader_does_not_require_amount(monkeypatch):
    from core import zg_screen

    rows = [
        ("2026-08-05", 10.0, 10.5, 9.5, 10.2, 1000.0)
        for _ in range(60)
    ]

    class Cursor:
        def __init__(self, values):
            self.values = values

        def fetchall(self):
            return self.values

    class Connection:
        def execute(self, sql, params=()):
            if sql.startswith("PRAGMA"):
                return Cursor(
                    [
                        (0, name)
                        for name in ("code", "date", "open", "high", "low", "close", "volume")
                    ]
                )
            assert "amount" not in sql
            assert params == ("600000",)
            return Cursor(rows)

        def close(self):
            pass

    monkeypatch.setattr(zg_screen.sqlite3, "connect", lambda _path: Connection())

    frame = zg_screen._load_klines("600000")

    assert frame is not None
    assert list(frame.columns) == ["date", "open", "high", "low", "close", "volume"]
    assert len(frame) == 60


def test_prepare_zg_frame_preserves_valid_screening_columns(sample_frame):
    sample_frame["pct_chg"] = np.linspace(-1.0, 2.0, len(sample_frame))
    sample_frame["turnover"] = np.linspace(2.0, 8.0, len(sample_frame))

    prepared = _module().prepare_zg_frame(sample_frame)

    assert prepared["pct_chg"].tolist() == pytest.approx(sample_frame["pct_chg"])
    assert prepared["turnover"].tolist() == pytest.approx(sample_frame["turnover"])


def test_timezone_aware_dates_preserve_exchange_calendar_day(sample_frame):
    module = _module()
    frame = sample_frame.copy()
    frame["date"] = frame["date"].dt.tz_localize("Asia/Shanghai")

    result = module.build_zg_bundle("600000", frame)

    assert result["as_of"] == frame["date"].iloc[-1].strftime("%Y-%m-%d")


def test_screener_failures_are_sanitized(monkeypatch, sample_frame):
    module = _module()

    def broken(code, frame=None):
        raise RuntimeError("secret database path C:/private/market.sqlite")

    monkeypatch.setattr(module, "SCREENERS", {"broken": broken})
    result = module.run_screeners("600000", sample_frame)["broken"]

    assert result["error"] == "SCREENER_FAILED"
    assert "secret" not in json.dumps(result)


def test_json_safe_supports_common_date_values(sample_frame):
    module = _module()
    result = module.build_zg_bundle(
        "600000",
        sample_frame,
        screener_results={
            "dates": {
                "hit": False,
                "score": 0,
                "details": "date values",
                "date": date(2026, 8, 5),
                "datetime": datetime(2026, 8, 5, 9, 30, tzinfo=timezone.utc),
                "numpy_date": np.datetime64("2026-08-05"),
            }
        },
    )
    values = next(signal for signal in result["signals"] if signal["name"] == "dates")["values"]

    assert values["date"] == "2026-08-05"
    assert values["datetime"].startswith("2026-08-05T09:30:00")
    assert values["numpy_date"] == "2026-08-05"


def test_shared_frame_screeners_enforce_minimum_rows_and_order(sample_frame):
    from core import zg_screen

    assert zg_screen.screen_Tepu("600000", sample_frame.iloc[:1])["details"] == "数据不足"

    shuffled = sample_frame.sample(frac=1, random_state=7).reset_index(drop=True)
    expected = {
        name: screener("600000", sample_frame)
        for name, screener in zg_screen.SCREENERS.items()
    }
    actual = {
        name: screener("600000", shuffled)
        for name, screener in zg_screen.SCREENERS.items()
    }

    assert actual == expected
