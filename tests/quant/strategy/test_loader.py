"""loader.py：加载、引用校验、规范化哈希与运行身份。"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from core.quant.errors import StrategyValidationError
from core.quant.strategy.loader import (
    canonical_json,
    load_strategy,
    parse_strategy,
    run_identity,
    strategy_hash,
)

STRATEGY_DIR = Path(__file__).resolve().parents[3] / "config" / "quant" / "strategies"


def _payload(**overrides) -> dict:
    payload = {
        "strategy_id": "t1",
        "version": "1.0.0",
        "universe": "current_mainboard_non_st",
        "factors": [{"name": "zg.b1.v1", "params": {}}],
        "entry": {"field": "zg.b1.v1.compat_hit_4_of_5", "op": "eq", "value": True},
    }
    payload.update(overrides)
    return payload


class TestLoadBuiltinStrategies:
    def test_all_builtin_strategy_files_load(self):
        files = sorted(STRATEGY_DIR.glob("*.json"))
        assert len(files) >= 4
        for file in files:
            spec = load_strategy(file)
            assert spec.strategy_id

    def test_missing_file_rejected(self):
        with pytest.raises(StrategyValidationError):
            load_strategy(STRATEGY_DIR / "no_such.json")

    def test_invalid_json_rejected(self, tmp_path):
        bad = tmp_path / "bad.json"
        bad.write_text("{not json", encoding="utf-8")
        with pytest.raises(StrategyValidationError):
            load_strategy(bad)


class TestReferenceValidation:
    def test_unknown_factor_rejected(self):
        with pytest.raises(StrategyValidationError, match="unknown factor"):
            parse_strategy(_payload(factors=[{"name": "no.such.v9"}]))

    def test_unknown_column_rejected(self):
        with pytest.raises(StrategyValidationError, match="no output column"):
            parse_strategy(
                _payload(
                    entry={
                        "field": "zg.b1.v1.no_such_column",
                        "op": "eq",
                        "value": True,
                    }
                )
            )

    def test_unknown_ranking_field_rejected(self):
        with pytest.raises(StrategyValidationError, match="ranking|unknown|no output"):
            parse_strategy(
                _payload(ranking={"field": "zg.b1.v1.missing", "direction": "desc"})
            )

    def test_composite_requires_all_three_factors(self):
        with pytest.raises(StrategyValidationError, match="composite_score"):
            parse_strategy(
                _payload(
                    factors=[{"name": "zg.b1.v1"}],
                    entry={
                        "field": "composite_score",
                        "op": "gte",
                        "value": 65,
                    },
                )
            )

    def test_field_without_dot_rejected(self):
        with pytest.raises(StrategyValidationError, match="must be"):
            parse_strategy(_payload(entry={"field": "score", "op": "gte", "value": 1}))

    def test_exit_tree_fields_validated(self):
        with pytest.raises(StrategyValidationError):
            parse_strategy(
                _payload(exit={"field": "zg.b1.v1.bad_column", "op": "eq", "value": 1})
            )


class TestHash:
    def test_hash_stable_and_key_order_independent(self):
        spec = parse_strategy(_payload())
        reordered = parse_strategy(
            {
                "entry": _payload()["entry"],
                "factors": _payload()["factors"],
                "universe": "current_mainboard_non_st",
                "version": "1.0.0",
                "strategy_id": "t1",
            }
        )
        assert strategy_hash(spec) == strategy_hash(reordered)
        assert canonical_json(spec) == canonical_json(reordered)

    def test_hash_changes_with_content(self):
        base = parse_strategy(_payload())
        changed = parse_strategy(_payload(version="1.0.1"))
        assert strategy_hash(base) != strategy_hash(changed)

    def test_params_are_part_of_hash(self):
        base = parse_strategy(_payload())
        with_param = parse_strategy(
            _payload(factors=[{"name": "zg.b1.v1", "params": {"j_threshold": 20.0}}])
        )
        assert strategy_hash(base) != strategy_hash(with_param)

    def test_builtin_strategies_have_distinct_hashes(self):
        hashes = {
            strategy_hash(load_strategy(file))
            for file in STRATEGY_DIR.glob("*.json")
        }
        assert len(hashes) == len(list(STRATEGY_DIR.glob("*.json")))


class TestRunIdentity:
    def test_deterministic(self):
        spec = parse_strategy(_payload())
        first = run_identity(spec, "dv-1", "engine-1", 42)
        second = run_identity(spec, "dv-1", "engine-1", 42)
        assert first == second

    def test_changes_with_each_component(self):
        spec = parse_strategy(_payload())
        base = run_identity(spec, "dv-1", "engine-1", 42)
        assert run_identity(spec, "dv-2", "engine-1", 42) != base
        assert run_identity(spec, "dv-1", "engine-2", 42) != base
        assert run_identity(spec, "dv-1", "engine-1", 43) != base
