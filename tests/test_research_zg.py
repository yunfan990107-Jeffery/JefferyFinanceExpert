import importlib
import json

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
        "周线B1": {"hit": False, "score": 1, "details": "1/3"},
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
        "周线B1",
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
        "周线B1": "medium",
        "B2": "short",
        "Tepu": "medium",
        "单针": "short",
    }


def test_run_screeners_isolates_each_failure(monkeypatch, caplog):
    module = _module()

    def succeeds(code):
        assert code == "600000"
        return {"hit": True, "score": 3, "details": "3/3"}

    def fails(code):
        raise RuntimeError(f"boom for {code}")

    monkeypatch.setattr(module, "SCREENERS", {"B1": succeeds, "B2": fails})

    result = module.run_screeners("600000")

    assert result["B1"] == {"hit": True, "score": 3, "details": "3/3"}
    assert result["B2"] == {
        "hit": False,
        "score": 0,
        "details": "计算失败",
        "error": "boom for 600000",
    }
    assert "B2" in caplog.text


@pytest.mark.parametrize(
    "bad_result",
    [
        pytest.param(
            {"hit": "yes", "score": 3, "details": "3/3"}, id="non-boolean-hit"
        ),
        pytest.param(
            {"hit": True, "score": 3, "details": object()}, id="non-json-details"
        ),
    ],
)
def test_run_screeners_isolates_malformed_result(monkeypatch, bad_result):
    module = _module()
    monkeypatch.setattr(module, "SCREENERS", {"B1": lambda _code: bad_result})

    result = module.run_screeners("600000")

    assert result["B1"]["hit"] is False
    assert result["B1"]["score"] == 0
    assert result["B1"]["details"] == "计算失败"
    assert result["B1"]["error"]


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


def test_zg_endpoint_runs_screeners_then_loads_once_and_builds(monkeypatch):
    import core.portfolio as portfolio

    monkeypatch.setattr(portfolio, "init_tables", lambda: None)
    api_main = importlib.import_module("api.main")
    calls = []
    frame = pd.DataFrame({"sentinel": range(60)})
    screener_results = {"B1": {"hit": True, "score": 5, "details": "5/6"}}
    bundle = {"code": "600000", "chart": {}, "signals": []}

    def fake_run_screeners(code):
        calls.append(("screen", code))
        return screener_results

    def fake_load(code):
        calls.append(("load", code))
        return frame

    def fake_build(code, loaded_frame, *, screener_results):
        calls.append(("build", code, loaded_frame, screener_results))
        return bundle

    monkeypatch.setattr(api_main, "run_screeners", fake_run_screeners, raising=False)
    monkeypatch.setattr(api_main, "_load_zg_frame", fake_load, raising=False)
    monkeypatch.setattr(api_main, "build_zg_bundle", fake_build, raising=False)

    response = api_main.zg_analysis("600000")

    assert response == {"data": bundle}
    assert calls == [
        ("screen", "600000"),
        ("load", "600000"),
        ("build", "600000", frame, screener_results),
    ]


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
