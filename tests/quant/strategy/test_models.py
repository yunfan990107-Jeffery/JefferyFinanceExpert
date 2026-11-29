"""models.py：策略规格与条件树模型校验。"""
from __future__ import annotations

import pytest
from pydantic import ValidationError

from core.quant.errors import StrategyValidationError
from core.quant.strategy.models import (
    Condition,
    ExecutionSpec,
    FactorRef,
    PortfolioSpec,
    RankingSpec,
    StrategySpec,
    collect_leaf_conditions,
    collect_referenced_fields,
)


def _spec(**overrides) -> StrategySpec:
    payload = {
        "strategy_id": "t1",
        "version": "1.0.0",
        "universe": "current_mainboard_non_st",
        "factors": [{"name": "zg.b1.v1"}],
        "entry": {"field": "zg.b1.v1.hit", "op": "eq", "value": True},
    }
    payload.update(overrides)
    return StrategySpec.model_validate(payload)


class TestCondition:
    def test_leaf_ok(self):
        leaf = Condition.model_validate(
            {"field": "a.b", "op": "gte", "value": 65}
        )
        assert leaf.field == "a.b"

    def test_leaf_missing_value_rejected(self):
        with pytest.raises(ValidationError):
            Condition.model_validate({"field": "a.b", "op": "gte"})

    def test_bool_with_numeric_op_rejected(self):
        with pytest.raises(ValidationError):
            Condition.model_validate(
                {"field": "a.b", "op": "gt", "value": True}
            )

    def test_mixed_group_and_leaf_rejected(self):
        with pytest.raises(ValidationError):
            Condition.model_validate(
                {
                    "field": "a.b",
                    "op": "eq",
                    "value": 1,
                    "all": [{"field": "c.d", "op": "eq", "value": 2}],
                }
            )

    def test_multiple_groups_rejected(self):
        with pytest.raises(ValidationError):
            Condition.model_validate(
                {
                    "all": [{"field": "a.b", "op": "eq", "value": 1}],
                    "any": [{"field": "c.d", "op": "eq", "value": 2}],
                }
            )

    def test_empty_all_rejected(self):
        with pytest.raises(ValidationError):
            Condition.model_validate({"all": []})

    def test_not_alias(self):
        node = Condition.model_validate(
            {"not": {"field": "a.b", "op": "eq", "value": 1}}
        )
        assert node.not_ is not None
        assert node.not_.field == "a.b"


class TestStrategySpec:
    def test_valid_spec(self):
        spec = _spec()
        assert spec.factors[0].name == "zg.b1.v1"
        assert spec.execution.signal_at == "close"

    def test_bad_version_rejected(self):
        with pytest.raises(ValidationError):
            _spec(version="1.0")

    def test_unknown_universe_rejected(self):
        with pytest.raises(ValidationError):
            _spec(universe="all_a_shares")

    def test_unknown_exit_profile_rejected(self):
        with pytest.raises(ValidationError):
            _spec(exit_profile="magic_exit")

    @pytest.mark.parametrize(
        "profile",
        [
            "zg_swing_v1",
            "zg_brick_v1",
            "zg_standard_v2",
            "zg_brick_ultrashort_v2",
            "zg_3221_v1",
            "zg_brick_3221_ultrashort_v1",
        ],
    )
    def test_zg_exit_profiles_are_supported(self, profile):
        assert _spec(exit_profile=profile).exit_profile == profile

    def test_duplicate_factors_rejected(self):
        with pytest.raises(ValidationError):
            _spec(
                factors=[
                    {"name": "zg.b1.v1"},
                    {"name": "zg.b1.v1"},
                ]
            )

    def test_empty_factors_rejected(self):
        with pytest.raises(ValidationError):
            _spec(factors=[])

    def test_extra_field_rejected(self):
        with pytest.raises(ValidationError):
            _spec(surprise=1)

    def test_execution_values_validated(self):
        with pytest.raises(ValidationError):
            ExecutionSpec.model_validate({"signal_at": "open"})
        assert (
            ExecutionSpec.model_validate({"fill_at": "same_close"}).fill_at
            == "same_close"
        )
        with pytest.raises(ValidationError):
            ExecutionSpec.model_validate({"fill_at": "intraday_vwap"})

    def test_execution_can_override_entry_and_exit_timing(self):
        execution = ExecutionSpec.model_validate(
            {
                "fill_at": "next_open",
                "entry_fill_at": "same_close_with_limit_fallback",
                "exit_fill_at": "next_open",
            }
        )

        assert (
            execution.effective_entry_fill_at
            == "same_close_with_limit_fallback"
        )
        assert execution.effective_exit_fill_at == "next_open"

    def test_legacy_fill_at_still_controls_both_sides(self):
        execution = ExecutionSpec.model_validate({"fill_at": "same_close"})

        assert execution.effective_entry_fill_at == "same_close"
        assert execution.effective_exit_fill_at == "same_close"

    @pytest.mark.parametrize(
        ("field", "value"),
        [
            ("entry_fill_at", "intraday_vwap"),
            ("exit_fill_at", "same_close_with_limit_fallback"),
        ],
    )
    def test_independent_execution_values_are_validated(self, field, value):
        with pytest.raises(ValidationError):
            ExecutionSpec.model_validate({field: value})

    def test_portfolio_bounds(self):
        with pytest.raises(ValidationError):
            PortfolioSpec(max_positions=0, target_weight=0.1)
        with pytest.raises(ValidationError):
            PortfolioSpec(max_positions=10, target_weight=1.5)

    def test_ranking_direction_validated(self):
        with pytest.raises(ValidationError):
            RankingSpec(field="x", direction="down")


class TestCollectHelpers:
    def test_collect_leaves_and_fields(self):
        tree = Condition.model_validate(
            {
                "all": [
                    {"field": "a.b", "op": "eq", "value": 1},
                    {
                        "any": [
                            {"field": "c.d", "op": "lt", "value": 2},
                            {"not": {"field": "e.f", "op": "gte", "value": 3}},
                        ]
                    },
                ]
            }
        )
        leaves = collect_leaf_conditions(tree)
        assert [leaf.field for leaf in leaves] == ["a.b", "c.d", "e.f"]
        assert collect_referenced_fields(tree) == {"a.b", "c.d", "e.f"}

    def test_collect_from_none(self):
        assert collect_referenced_fields(None) == set()
