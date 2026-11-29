import importlib
import pandas as pd


def test_training_purges_whole_unfinished_episode():
    m=importlib.import_module('core.quant.research.holding_state_exit')
    f=pd.DataFrame(dict(episode_id=['a','a','b'],trade_date=pd.to_datetime(['2020-01-01']*3),
        label_date=pd.to_datetime(['2020-02-01','2020-02-01','2022-01-01']),target=[1,2,3]))
    assert m.training_rows(f,pd.Timestamp('2021-01-01')).episode_id.tolist()==['a','a']


def test_episode_equal_weights_not_day_equal_weights():
    m=importlib.import_module('core.quant.research.holding_state_exit')
    f=pd.DataFrame(dict(episode_id=['a','a','b']))
    w=m.episode_weights(f)
    assert w.tolist()==[.5,.5,1.]


def test_reentry_resets_peak_and_holding_age():
    m=importlib.import_module('core.quant.research.holding_state_exit')
    state={}
    a=m.observe(state,'x','2020-01-01',10,100.,100.)
    b=m.observe(state,'x','2020-01-01',12,110.,100.)
    c=m.observe(state,'x','2020-02-01',30,80.,80.)
    assert a['age']==1 and b['age']==3
    assert c['age']==1 and c['peak_return']==0 and c['drawdown']==0


def test_panel_peak_does_not_see_future_high_and_blocked_exit_has_no_target():
    from core.quant.research.strategy_one_d35 import build_panel
    from core.quant.engine.costs import CostModel
    days=pd.date_range('2020-01-01',periods=4)
    bars=pd.DataFrame(dict(ts_code=['x']*4,trade_date=days,open=[100.,101.,102.,103.],
        high=[105.]*4,low=[95.]*4,close=[100.,101.,102.,103.],
        continuous_close=[100.,101.,102.,103.],up_limit=[110.]*4,down_limit=[90.]*4,
        volume_shares=[100000.]*4,is_suspended=[False,True,False,False],ordinal=range(4),
        ma5=[100.]*4,ma20=[100.]*4,low_volatility=[-.01]*4,momentum_change=[.01]*4))
    trades=pd.DataFrame(dict(ts_code=['x'],entry_date=[days[0]],exit_date=[days[3]],
        entry_order_id=['a'],quantity_bought=[100]))
    trades['entry_date']=trades.entry_date.astype(str)
    trades['exit_date']=trades.exit_date.astype(str)
    a=build_panel(bars,trades,CostModel.load_defaults())
    bars.loc[2,'continuous_close']=200.
    b=build_panel(bars,trades,CostModel.load_defaults())
    assert a.age.tolist()==[1,2,3]
    pd.testing.assert_frame_equal(a.loc[:1,['age','peak_return','drawdown']],b.loc[:1,['age','peak_return','drawdown']])
    assert pd.isna(a.target.iloc[0])


def test_future_episode_cannot_change_2021_model():
    m=importlib.import_module('core.quant.research.holding_state_exit')
    f=pd.DataFrame(dict(episode_id=[str(i) for i in range(101)],
        trade_date=pd.to_datetime(['2020-01-01']*100+['2021-01-01']),
        label_date=pd.to_datetime(['2020-02-01']*100+['2022-01-01']),target=[.01]*101))
    for c in m.FEATURES:f[c]=1.
    a,_=m.fit_models(f)
    f.loc[100,'target']=.3
    b,_=m.fit_models(f)
    assert a[2021]==b[2021]
