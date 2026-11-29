import pytest

from core.quant.research.breadth_neutral_catalog import (
    BREADTH_TAIL,
    CANDIDATES,
    EVENT_MATCHED_MIN,
    RIDGE_INCREMENT_MIN,
    SCORE_TAIL,
    CandidateSpec,
    validate_catalog,
)


def test_catalog_has_only_two_primary_candidates_and_frozen_gates():
    assert [item.candidate_id for item in CANDIDATES] == [
        "breadth_gate",
        "breadth_neutral_ridge",
    ]
    assert BREADTH_TAIL == 0.80
    assert SCORE_TAIL == 0.80
    assert EVENT_MATCHED_MIN == 0.50
    assert RIDGE_INCREMENT_MIN == 0.30


def test_catalog_rejects_duplicate_candidate_ids():
    item = CandidateSpec("duplicate", "gate")
    with pytest.raises(ValueError, match="unique"):
        validate_catalog((item, item))


@pytest.mark.parametrize("value", [-0.01, 0.0, 1.0, 1.01])
def test_catalog_rejects_tail_outside_open_unit_interval(value):
    with pytest.raises(ValueError, match="tail"):
        validate_catalog(CANDIDATES, breadth_tail=value)


def test_candidate_rejects_unknown_kind():
    with pytest.raises(ValueError, match="kind"):
        CandidateSpec("x", "oracle")
