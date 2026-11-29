from dataclasses import replace
from importlib import import_module


def policy():
    return import_module('core.strategy_exit_research.policy')


def state(**kwargs):
    d = dict(age=5, gain=-.02, close=9.8, ma5=10., prior_min=9.9,
             relative=-.02, peak=10.1, unit_cost=10., atr=.2)
    return policy().State(**(d | kwargs))


def test_early_needs_landmark_and_is_independent_of_sector():
    decide = policy().decide
    assert decide('break5', state(relative=None)) == 'early'
    assert decide('break5', state(prior_min=9.8)) is None
    assert decide('break5', state(age=4)) is None
    assert decide('break5', state(gain=.001)) is None


def test_industry_boundary_and_unknown():
    decide = policy().decide
    assert decide('industry5', state()) == 'early'
    assert decide('industry5', state(relative=-.0199)) is None
    assert decide('industry5', state(relative=None)) is None


def test_extension_requires_all_three_and_has_hard_clock():
    decide = policy().decide
    a = state(age=20, gain=.05, close=11., ma5=10., relative=.01)
    assert decide('extend25', a) == 'extend'
    assert decide('extend25', replace(a, relative=0.)) is None
    assert decide('extend25', replace(a, age=24, close=9.9), extended=True) == 'trail'
    assert decide('extend25', replace(a, age=25), extended=True) == 'trail'


def test_giveback_and_atr_are_different_not_repeated():
    decide = policy().decide
    a = state(age=12, gain=.025, close=10.25, ma5=10.4, peak=10.6, atr=.19)
    assert decide('giveback25', a) == 'trim'
    assert decide('atr25', a) is None
    assert decide('atr25', replace(a, atr=.1)) == 'trim'
    assert decide('giveback25', a, handled=True) is None
    assert decide('giveback25', replace(a, age=20)) is None
