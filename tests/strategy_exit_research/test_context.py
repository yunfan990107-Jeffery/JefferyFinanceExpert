from importlib import import_module


def test_peer_path_excludes_target_and_needs_every_day():
    relative = import_module('core.strategy_exit_research.context').relative_return
    # Six members; the target contributed .10, the other five averaged .02.
    agg = {('A', 1): (6, .20), ('A', 2): (5, .05)}
    own = {('X', 1): ('A', .10), ('X', 2): ('B', .10)}
    assert abs(relative('X', 'A', [1, 2], .04, agg, own)-(.04-(1.02*1.01-1)))<1e-12
    assert relative('X', 'A', [1, 3], .04, agg, own) is None
    assert relative('X', 'A', [2], .04, agg, {('X', 2): ('A', .02)}) is None
