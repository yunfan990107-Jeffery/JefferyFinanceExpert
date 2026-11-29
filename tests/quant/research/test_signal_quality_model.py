import numpy as np
import pandas as pd
import pytest

from core.quant.research.signal_quality_model import fit_ridge


def _training():
    return pd.DataFrame({
        "a": [1.0, 2.0, np.nan, 4.0, 5.0],
        "b": [9.0, 7.0, 5.0, 3.0, 1.0],
        "constant": 2.0,
        "target": [1.0, 2.0, 3.0, 4.0, 5.0],
    })


def test_ridge_preprocessing_is_fit_on_training_only():
    train = _training()
    model = fit_ridge(train, ("a", "b", "constant"), target="target", alpha=10.0)
    test = pd.DataFrame({"a": [np.nan, 10.0], "b": [2.0, 4.0], "constant": 2.0})
    before = model.predict(test)
    changed = test.copy()
    changed["future_only"] = 1e9
    np.testing.assert_allclose(before, model.predict(changed))
    assert model.medians[0] == 3.0
    assert model.scales[2] == 1.0


def test_ridge_is_reproducible_and_preserves_feature_order():
    train = _training()
    first = fit_ridge(train, ("a", "b"), target="target", alpha=10.0)
    second = fit_ridge(train, ("a", "b"), target="target", alpha=10.0)
    np.testing.assert_allclose(first.coefficients, second.coefficients)
    assert first.feature_ids == ("a", "b")
    with pytest.raises(ValueError, match="missing model features"):
        first.predict(pd.DataFrame({"a": [1.0]}))


def test_ridge_rejects_target_leakage_and_invalid_alpha():
    train = _training()
    with pytest.raises(ValueError, match="target cannot be a feature"):
        fit_ridge(train, ("a", "target"), target="target")
    with pytest.raises(ValueError, match="alpha"):
        fit_ridge(train, ("a", "b"), target="target", alpha=0)
