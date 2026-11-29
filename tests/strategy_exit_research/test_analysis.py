from importlib import import_module
import pandas as pd


def test_only_joint_mature_paths_are_scored_and_censor_is_not_zero():
    fn=import_module('core.strategy_exit_research.analysis').pair_paths
    p=pd.DataFrame([dict(episode_id=e,scenario=m,status=s,economic_return_pct=r,economic_net_pnl=r,
        signal_date='2020-01-02',intervention=None) for e,m,s,r in [
        ('A','baseline','complete',1.),('A','break5','complete',2.),
        ('B','baseline','complete',-2.),('B','break5','censored',None)]])
    got=fn(p,'break5')
    assert len(got)==1 and got.delta.iloc[0]==1.
