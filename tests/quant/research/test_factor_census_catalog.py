from __future__ import annotations

import pytest

from core.quant.research.factor_census_catalog import FACTORS, validate_catalog


def test_catalog_is_unique_and_never_reuses_failed_composite_scores() -> None:
    ids = [factor.factor_id for factor in FACTORS]

    assert len(ids) == len(set(ids))
    assert len(ids) >= 40
    assert not any("entry_hit" in factor.source for factor in FACTORS)
    assert not any("score_0_100" in factor.source for factor in FACTORS)


def test_conditional_factors_have_lower_but_explicit_coverage_gate() -> None:
    by_kind = {}
    for factor in FACTORS:
        by_kind.setdefault(factor.kind, set()).add(factor.minimum_coverage)

    assert by_kind["conditional"] == {0.02}
    assert by_kind["cross_section"] == {0.20}
    assert by_kind["industry"] == {0.20}
    assert by_kind["style"] == {0.20}


def test_catalog_rejects_duplicate_ids() -> None:
    with pytest.raises(ValueError, match="unique"):
        validate_catalog((FACTORS[0], FACTORS[0]))

