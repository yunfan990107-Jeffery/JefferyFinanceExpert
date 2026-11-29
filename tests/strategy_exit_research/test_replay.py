from importlib import import_module

import pandas as pd

from core.quant.engine.costs import CostModel
from core.quant.research.executable_exit_paths import EntryEpisode


def fixture():
    days = list(pd.bdate_range('2020-01-02', periods=31).date)
    code = '000001.SZ'
    bars = pd.DataFrame(dict(ts_code=code, trade_date=days, open=10., high=11., low=9., close=10.,
        continuous_close=10., adj_factor=1., ma5=10., atr14=.2, volume_shares=1e6,
        up_limit=11., down_limit=9., is_st_approx=False, is_suspended=False,
        is_tradable=True, is_entry_eligible=True, limit_status='normal'))
    return EntryEpisode('case', code, days[0], days[1], 1000), bars, days


def test_fixed_entry_and_early_order_are_next_market_open():
    entry, bars, days = fixture()
    bars.loc[5, ['close', 'continuous_close']] = 9.8
    replay = import_module('core.strategy_exit_research.replay').replay
    a, _, baseline = replay(entry, bars, days, pd.DataFrame(), CostModel(), 'baseline')
    b, _, early = replay(entry, bars, days, pd.DataFrame(), CostModel(), 'break5')
    assert baseline.fills[0].trade_date == early.fills[0].trade_date == days[1]
    assert baseline.fills[-1].trade_date == days[21]
    assert early.fills[-1].trade_date == days[6]
    assert b['intervention'] == 'early'
    assert a['status'] == b['status'] == 'complete'


def test_hard_stop_takes_priority_over_trim_or_early_exit():
    entry, bars, days = fixture()
    bars.loc[5, ['close', 'continuous_close']] = 9.2
    replay = import_module('core.strategy_exit_research.replay').replay
    label, _, result = replay(entry, bars, days, pd.DataFrame(), CostModel(), 'break5')
    assert result.fills[-1].reason == 'stop_loss'
    assert label['intervention'] is None


def test_extend_only_expiry_and_trail_exits_after_close():
    entry, bars, days = fixture()
    bars.loc[20, ['close', 'continuous_close']] = 10.7
    bars.loc[21, ['close', 'continuous_close']] = 9.9
    replay = import_module('core.strategy_exit_research.replay').replay
    label, _, result = replay(entry, bars, days, pd.DataFrame(), CostModel(), 'extend25',
                              relative={20: .015})
    assert label['intervention'] == 'extend'
    assert result.fills[-1].trade_date == days[22]
    assert result.fills[-1].reason == 'd57_trail'


def test_early_exit_waits_for_legal_open_without_same_close_fill():
    entry,bars,days=fixture()
    bars.loc[5,['close','continuous_close']]=9.8
    bars.loc[6,'is_suspended']=True
    replay=import_module('core.strategy_exit_research.replay').replay
    label,_,result=replay(entry,bars,days,pd.DataFrame(),CostModel(),'break5')
    assert result.fills[-1].trade_date==days[7]
    assert label['intervention_day']==days[5]


def test_hard_stop_cancels_partial_trim_without_overselling():
    entry,bars,days=fixture()
    bars.loc[3,['close','continuous_close']]=10.8
    bars.loc[5,['close','continuous_close','ma5']]=[10.3,10.3,10.6]
    bars.loc[6,['volume_shares','close','continuous_close']]=[1000.,9.2,9.2]
    replay=import_module('core.strategy_exit_research.replay').replay
    label,_,result=replay(entry,bars,days,pd.DataFrame(),CostModel(),'giveback25')
    sells=[f for f in result.fills if f.side.value=='sell']
    assert len(sells)==2 and sum(f.quantity for f in sells)==1000
    assert sells[0].quantity==100 and sells[-1].reason=='stop_loss'
    assert label['status']=='complete'
