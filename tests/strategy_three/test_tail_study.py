import importlib
import pandas as pd
import pytest


def test_tail_measures_use_whole_cohort_and_common_baseline_winners():
    try:
        m=importlib.import_module('core.strategy_three.tail_study')
    except ModuleNotFoundError:
        pytest.fail('tail attribution measures not implemented')
    old=pd.Series([-.5,-.2,-.1,.1,.2,.3,.5,1.,2.,3.])
    new=old.clip(lower=-.1)
    result=m.tail_measures(new,old)
    assert result['es5']==-.1 and result['es5_gain']==.4
    assert result['winner_retention']==1. and result['loss10_rate']==0.
