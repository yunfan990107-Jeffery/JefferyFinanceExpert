"""report.py 与 experiments.py：报告结构与内存实验仓库。"""
from __future__ import annotations

import math

import pytest

from core.quant.analytics.experiments import InMemoryExperimentStore
from core.quant.analytics.report import build_report, to_json, to_markdown


def _report(**overrides):
    payload = {
        "run_id": "run-1",
        "strategy_id": "zg_combo_v1",
        "strategy_hash": "abc123",
        "data_version": "dv-1",
        "engine_version": "eng-1",
        "seed": 42,
        "cost_model": {"commission_rate": 0.00025},
        "metrics": {"total_return": 0.1, "win_rate": float("nan")},
        "reject_reasons": {"suspended": 2},
        "sample_start": "2016-01-01",
        "sample_end": "2024-12-31",
    }
    payload.update(overrides)
    return build_report(**payload)


class TestReport:
    def test_quality_assumptions_are_explicit(self):
        report = _report()
        ids = {lim["id"] for lim in report["limitations"]}
        assert {
            "historical_universe",
            "historical_st_approx",
            "daily_bar_fill_model",
            "cost_parameters",
            "corporate_action_scope",
        } == ids
        assert report["environment"]["execution"]["fill_at"] == "next_open"
        assert report["environment"]["execution"]["transaction_price_basis"] == "raw"

    def test_nan_serialized_to_null(self):
        report = _report()
        assert report["metrics"]["win_rate"] is None

    def test_inf_serialized_as_string(self):
        report = _report(metrics={"profit_factor": float("inf")})
        assert report["metrics"]["profit_factor"] == "inf"

    def test_json_roundtrip(self):
        report = _report()
        import json

        loaded = json.loads(to_json(report))
        assert loaded["run_id"] == "run-1"

    def test_markdown_contains_limitations(self):
        markdown = to_markdown(_report())
        assert "历史股票池" in markdown
        assert "历史 ST 为名称近似" in markdown
        assert "日线保守成交模型" in markdown
        assert "费用参数" in markdown
        assert "公司行动范围" in markdown

    def test_mixed_entry_execution_is_recorded_and_disclosed(self):
        report = _report(
            entry_fill_at="same_close_with_limit_fallback",
            exit_fill_at="next_open",
        )

        execution = report["environment"]["execution"]
        assert execution["entry_fill_at"] == "same_close_with_limit_fallback"
        assert execution["exit_fill_at"] == "next_open"
        assert any(
            item["id"] == "same_close_entry_model"
            for item in report["limitations"]
        )


class TestInMemoryExperimentStore:
    def test_full_lifecycle(self):
        store = InMemoryExperimentStore()
        run_id = store.begin_run({"run_id": "r1", "strategy_id": "s1"})
        assert run_id == "r1"
        store.save_trades("r1", [{"ts_code": "600000.SH"}])
        store.save_equity("r1", [{"trade_date": "2024-01-02", "equity": 100.0}])
        store.save_metrics("r1", {"total_return": 0.1})
        store.finish_run("r1", "success")

        assert store.runs["r1"].status == "success"
        assert len(store.trades["r1"]) == 1
        assert store.metrics["r1"]["total_return"] == 0.1

    def test_auto_generated_run_id(self):
        store = InMemoryExperimentStore()
        run_id = store.begin_run({})
        assert run_id
        assert run_id in store.runs

    def test_finish_with_error(self):
        store = InMemoryExperimentStore()
        run_id = store.begin_run({})
        store.finish_run(run_id, "failed", error="boom")
        assert store.runs[run_id].error == "boom"
