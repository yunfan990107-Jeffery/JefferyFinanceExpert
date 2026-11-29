import importlib
import pytest


def test_bootstrap_precision_must_allow_registered_holm_threshold():
    try:
        m=importlib.import_module('core.strategy_three.tail_stats_refine')
    except ModuleNotFoundError:
        pytest.fail('bootstrap resolution guard not implemented')
    with pytest.raises(ValueError,match='resolution'):
        m.check_resolution(2000,64,.05)
    assert m.check_resolution(10000,64,.05)<.05
