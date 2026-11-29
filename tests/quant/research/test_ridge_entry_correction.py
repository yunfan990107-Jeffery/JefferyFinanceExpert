import importlib
import numpy as np
import pytest


def test_frozen_legacy_thresholds_are_not_a_new_parameter_search():
    m=importlib.import_module('core.quant.research.strategy_one_d38')
    assert m.THRESHOLDS=={'aligned_ridge05':-.005,'aligned_ridge10':-.01,'aligned_ridge20':-.02}


def test_ridge_prediction_keeps_original_model_scale_and_intercept():
    m=importlib.import_module('core.quant.research.strategy_one_d38')
    model=dict(mean=[1,2],scale=[2,4],coef=[.1,.2],intercept=-.01)
    assert m.ridge_prediction(model,np.array([3,6]))==pytest.approx(.29)


def test_reused_replay_configuration_is_restored_even_on_failure(monkeypatch):
    m=importlib.import_module('core.quant.research.strategy_one_d38')
    original=(m.replay.OUTPUT,m.replay.MODES,m.replay.EntryAlignedExitRules)
    def fail():
        assert m.replay.OUTPUT==m.OUTPUT
        raise ValueError('synthetic replay failure')
    monkeypatch.setattr(m.replay,'run',fail)
    with pytest.raises(ValueError,match='synthetic'):
        m.run()
    assert (m.replay.OUTPUT,m.replay.MODES,m.replay.EntryAlignedExitRules)==original
