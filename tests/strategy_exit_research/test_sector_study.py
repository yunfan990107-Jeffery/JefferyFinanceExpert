from importlib import import_module
import pandas as pd


def test_same_date_frequency_controls_do_not_see_outcomes():
    fn = import_module('core.strategy_exit_research.sector_study').frequency_control
    f = pd.DataFrame({'trade_date':[1,1,1,2], 'episode_id':['A','B','C','D'],
        'gain':[-.01,-.02,-.03,-.01], 'target':[True,False,False,False], 'future_return':[1,2,3,4]})
    assert fn(f, ascending=True)=={'C'}
    assert fn(f.assign(future_return=[4,3,2,1]),ascending=True)=={'C'}
