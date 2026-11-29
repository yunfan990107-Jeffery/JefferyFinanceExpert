from datetime import date
import importlib
import pandas as pd
import pytest
from core.quant.research.executable_exit_paths import EntryEpisode,replay_path
from core.quant.engine.costs import CostModel


def module():
    return importlib.import_module('core.quant.research.expanded_exit_paths')


def sample():
    days=list(pd.bdate_range('2020-01-02',periods=90).date)
    bars=pd.DataFrame([dict(ts_code='A',trade_date=d,open=100.,high=101.,low=99.,close=100.,
        continuous_close=100.,volume_shares=100000.,up_limit=200.,down_limit=1.,
        is_suspended=False,is_st_approx=False,is_tradable=True,is_entry_eligible=True) for d in days])
    return days,bars,EntryEpisode('e','A',days[0],days[1],1000)


@pytest.mark.parametrize('kind',['plain','cash_after_sale','stock_rights','blocked_partial','censored','gap_stop'])
def test_compact_execution_matches_frozen_engine_labels_and_fills(kind):
    m=module();days,bars,entry=sample();actions=pd.DataFrame()
    if kind in {'cash_after_sale','stock_rights'}:
        actions=pd.DataFrame([dict(ts_code='A',record_date=days[2],ex_date=days[8],
            pay_date=days[10],div_listdate=days[12],cash_div=1.,stk_div=.5 if kind=='stock_rights' else 0.)])
    if kind=='blocked_partial':
        bars.loc[4:6,'is_suspended']=True;bars.loc[7:,'volume_shares']=2000
    if kind=='censored':bars=bars.iloc[:8];days=days[:8]
    if kind=='gap_stop':
        bars.loc[2,['close','continuous_close','low']]=[92.,92.,91.]
        bars.loc[3:,['open','close','continuous_close','high','low']]=[85.,85.,85.,86.,84.]
    costs=CostModel(slippage_rate=.001)
    actual=m.replay_paths(entry,bars,days,actions,costs)
    for label,result in actual:
        expected,old=replay_path(entry,bars,days,actions,costs,label['horizon'],label['risk_stop'])
        for key in expected:
            if pd.isna(expected[key]):assert pd.isna(label[key])
            elif isinstance(expected[key],float):assert label[key]==pytest.approx(expected[key])
            else:assert label[key]==expected[key]
        assert result.fills==old.fills
        assert result.corporate_actions==old.corporate_actions
        if kind=='plain':assert len(result.equity_curve)<len(old.equity_curve)


def test_checkpoint_identity_and_corruption_fail_closed(tmp_path):
    m=module();frames={'paths':pd.DataFrame({'a':[1,2]})}
    m.write_chunk(tmp_path,'first',frames)
    assert m.read_chunk(tmp_path,'first')['paths'].a.tolist()==[1,2]
    with pytest.raises(ValueError,match='identity'):m.read_chunk(tmp_path,'second')
    with (tmp_path/'paths.parquet').open('ab') as handle:handle.write(b'bad')
    with pytest.raises(ValueError,match='hash'):m.read_chunk(tmp_path,'first')


def test_preflight_keeps_year_spread_and_extreme_cases():
    from core.quant.research.strategy_one_d42 import preflight_ids
    _,_,base=sample()
    entries=[EntryEpisode(f'e{i:04d}','A',base.signal_date,base.entry_date,1000) for i in range(1000)]
    originals=pd.DataFrame({'return_pct':range(1000)},index=[e.episode_id for e in entries])
    chosen=set(preflight_ids(entries,originals,{'A':pd.DataFrame()}))
    import numpy as np
    assert all(entries[i].episode_id in chosen for i in np.linspace(0,999,32,dtype=int))
    assert {'e0000','e0001','e0998','e0999'}<=chosen


def test_path_archive_normalizes_text_representation_not_numeric_differences():
    from core.quant.research.expanded_exit_review import assert_same_paths
    a=pd.DataFrame({'censor_reason':pd.Series([None,'unclosed_position'],dtype='str'),'net_pnl':[None,1.]})
    b=pd.DataFrame({'censor_reason':pd.Series([None,'unclosed_position'],dtype=object),'net_pnl':[None,1.]})
    assert_same_paths(a,b)
    b.loc[1,'net_pnl']=1.0001
    with pytest.raises(AssertionError):assert_same_paths(a,b)
