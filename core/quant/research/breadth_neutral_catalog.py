"""Frozen D4 candidates and promotion thresholds."""
from __future__ import annotations

from dataclasses import dataclass


BREADTH_TAIL = 0.80
SCORE_TAIL = 0.80
EVENT_MATCHED_MIN = 0.50
RIDGE_INCREMENT_MIN = 0.30


@dataclass(frozen=True)
class CandidateSpec:
    candidate_id: str
    kind: str

    def __post_init__(self) -> None:
        if not self.candidate_id:
            raise ValueError("candidate id must be nonempty")
        if self.kind not in {"gate", "ridge"}:
            raise ValueError("candidate kind must be gate or ridge")


CANDIDATES = (
    CandidateSpec("breadth_gate", "gate"),
    CandidateSpec("breadth_neutral_ridge", "ridge"),
)


def validate_catalog(
    candidates=CANDIDATES,
    *,
    breadth_tail: float = BREADTH_TAIL,
    score_tail: float = SCORE_TAIL,
) -> None:
    ids = [item.candidate_id for item in candidates]
    if len(ids) != len(set(ids)):
        raise ValueError("candidate ids must be unique")
    if not 0 < breadth_tail < 1 or not 0 < score_tail < 1:
        raise ValueError("tail thresholds must lie in the open unit interval")
    if EVENT_MATCHED_MIN < 0 or RIDGE_INCREMENT_MIN < 0:
        raise ValueError("economic thresholds must be nonnegative")


validate_catalog()
CANDIDATE_IDS = tuple(item.candidate_id for item in CANDIDATES)
