import importlib
import numpy as np
import pandas as pd


def test_tree_learns_nonmonotone_state_interaction():
    m=importlib.import_module('core.quant.research.staged_exit')
    x=np.array([[0],[1],[2],[3]]*20,dtype=float)
    y=np.tile([0,1,1,0],20)
    tree=m.fit_tree(x,y,np.ones(80),depth=3,min_rows=5,min_weight=1)
    p=m.predict_tree(tree,np.array([[0],[1],[2],[3]],float))
    assert np.allclose(p,[0,1,1,0])


def test_tree_weighted_leaf_not_unweighted_mean():
    m=importlib.import_module('core.quant.research.staged_exit')
    tree=m.fit_tree(np.zeros((3,1)),np.array([0.,0.,1.]),np.array([.5,.5,1.]))
    assert m.predict_tree(tree,np.zeros((1,1)))[0]==.5


def test_forward_episode_purge_uses_latest_label_and_original_exit():
    m=importlib.import_module('core.quant.research.staged_exit')
    p=pd.DataFrame(dict(episode_id=['a','a','b'],trade_date=pd.to_datetime(['2020-01-01']*3),
        label_date=pd.to_datetime(['2020-02-01','2021-02-01','2020-02-01']),
        original_exit=pd.to_datetime(['2020-03-01','2020-03-01','2022-01-01']),target=[1.,2.,3.]))
    assert m.forward_train(p,pd.Timestamp('2021-01-01')).empty


def test_extension_requires_model_and_optional_trend():
    m=importlib.import_module('core.quant.research.staged_exit')
    assert m.extension_allowed(.006,101,100,102,False)
    assert not m.extension_allowed(.006,99,100,102,True)
    assert not m.extension_allowed(float('nan'),101,100,102,False)
    assert not m.extension_allowed(.004,101,100,102,False)


def test_after_twenty_only_forward_model_can_decide_extension():
    m=importlib.import_module('core.quant.research.staged_exit')
    assert m.stage_exit_reason(25,'combined',-.5,.01,101,100,102) is None
    assert m.stage_exit_reason(4,'early5',-.5,.01,101,100,102) is None
    assert m.stage_exit_reason(5,'early5',-.5,.01,101,100,102)=='nonlinear_early'


def test_forward_panel_has_independent_horizon_and_only_extends_time_exits():
    from core.quant.research.strategy_one_d36 import build_forward_panel
    from core.quant.engine.costs import CostModel
    days=pd.date_range('2020-01-01',periods=50);prices=np.arange(100.,150.)
    bars=pd.DataFrame(dict(ts_code=['x']*50,trade_date=days,open=prices,high=prices+1,low=prices-1,
        close=prices,continuous_close=prices,up_limit=prices*1.1,down_limit=prices*.9,
        volume_shares=[100000.]*50,is_suspended=[False]*50,ordinal=range(50),ma5=prices-1,
        ma20=prices-2,low_volatility=[-.01]*50,momentum_change=[.01]*50))
    trades=pd.DataFrame(dict(ts_code=['x','x'],entry_date=[str(days[0].date())]*2,
        exit_date=[str(days[20].date()),str(days[4].date())],entry_order_id=['a','b'],
        quantity_bought=[100]*2,exit_reason=['max_holding','stop_loss']))
    p=build_forward_panel(bars,trades,CostModel.load_defaults())
    a=p.loc[p.episode_id.eq('a')];b=p.loc[p.episode_id.eq('b')]
    assert a.age.max()==40 and b.age.max()==4
    assert a.iloc[0].label_date==days[6]
    assert np.isclose(a.iloc[0].target,106/101-1)
    assert a.loc[a.age.eq(21),'label_date'].iloc[0]>pd.Timestamp(trades.exit_date.iloc[0])
