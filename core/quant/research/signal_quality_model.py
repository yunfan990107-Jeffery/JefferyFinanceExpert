"""Dependency-free fixed ridge baseline for D3 walk-forward ranking."""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd


@dataclass(frozen=True)
class RidgeRankModel:
    feature_ids: tuple[str, ...]
    medians: np.ndarray
    means: np.ndarray
    scales: np.ndarray
    intercept: float
    coefficients: np.ndarray
    alpha: float

    def predict(self, frame: pd.DataFrame) -> np.ndarray:
        missing = set(self.feature_ids).difference(frame.columns)
        if missing:
            raise ValueError(f"missing model features: {sorted(missing)}")
        values = _numeric_matrix(frame, self.feature_ids)
        values = np.where(np.isfinite(values), values, self.medians)
        standardized = (values - self.means) / self.scales
        return self.intercept + standardized @ self.coefficients


def fit_ridge(
    frame: pd.DataFrame,
    feature_ids,
    *,
    target: str,
    alpha: float = 10.0,
) -> RidgeRankModel:
    ids = tuple(feature_ids)
    if not ids or len(set(ids)) != len(ids):
        raise ValueError("feature ids must be nonempty and unique")
    if target in ids:
        raise ValueError("target cannot be a feature")
    if alpha <= 0 or not np.isfinite(alpha):
        raise ValueError("alpha must be finite and positive")
    missing = set(ids).union({target}).difference(frame.columns)
    if missing:
        raise ValueError(f"missing training columns: {sorted(missing)}")
    target_values = pd.to_numeric(frame[target], errors="coerce").to_numpy(dtype=float)
    usable = np.isfinite(target_values)
    if usable.sum() < 2:
        raise ValueError("at least two finite targets are required")
    values = _numeric_matrix(frame.loc[usable], ids)
    medians = np.nanmedian(np.where(np.isfinite(values), values, np.nan), axis=0)
    medians = np.where(np.isfinite(medians), medians, 0.0)
    values = np.where(np.isfinite(values), values, medians)
    means = values.mean(axis=0)
    scales = values.std(axis=0)
    scales = np.where(np.isfinite(scales) & (scales > 1e-12), scales, 1.0)
    standardized = (values - means) / scales
    design = np.column_stack([np.ones(len(standardized)), standardized])
    penalty = np.eye(design.shape[1]) * alpha
    penalty[0, 0] = 0.0
    coefficients = np.linalg.solve(
        design.T @ design + penalty,
        design.T @ target_values[usable],
    )
    return RidgeRankModel(
        feature_ids=ids,
        medians=medians,
        means=means,
        scales=scales,
        intercept=float(coefficients[0]),
        coefficients=coefficients[1:],
        alpha=float(alpha),
    )


def _numeric_matrix(frame: pd.DataFrame, feature_ids: tuple[str, ...]) -> np.ndarray:
    return np.column_stack([
        pd.to_numeric(frame[feature_id], errors="coerce").to_numpy(dtype=float)
        for feature_id in feature_ids
    ])

