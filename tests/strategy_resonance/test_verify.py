from importlib import import_module

import pandas as pd


def test_explicit_recent_keeps_unknown_but_known_hit_dominates():
    fn = import_module('core.strategy_resonance.verify').explicit_recent
    assert fn({2: True}, 5, 3) == (True, 2)
    assert fn({1: True}, 5, 3) == (False, None)
    assert fn({}, 2, 5) == (None, None)
    assert fn({2: None}, 5, 3) == (None, None)
    assert fn({2: None, 3: True}, 5, 3) == (True, 3)


def test_independent_image_condition_recomputes_full_warmup():
    from core.strategy_three.b2_image import image_observations, image_conditions
    from tests.strategy_three.test_b2_image import bars
    # The existing fixture is not coupled to the implementation under audit.
    f = bars(80)
    fn = import_module('core.strategy_resonance.verify').independent_image
    expected = image_conditions(image_observations(f)).hit.to_numpy(bool)
    assert (fn(f, f.iloc[:0]) == expected).all()
