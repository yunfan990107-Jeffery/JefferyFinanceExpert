import importlib
import pandas as pd
import pytest


def module():
    try:
        return importlib.import_module('core.strategy_three.tail_inputs')
    except ModuleNotFoundError:
        pytest.fail('style-matched cash controls not implemented')


def test_same_day_industry_cash_and_style_caliper_are_all_enforced():
    m=module();day=pd.Timestamp('2020-01-02').date()
    frame=pd.DataFrame(dict(ts_code=[f'S{i:02d}' for i in range(20)],trade_date=day,industry='A',
        cash_hit=True,is_entry_eligible=True,is_tradable=True,research_eligible=True,strict_four=False,
        trend20=[i/20 for i in range(20)],vol20=[i/20 for i in range(20)],liquidity20=[i/20 for i in range(20)]))
    frame.loc[10,'strict_four']=True
    request=pd.DataFrame(dict(cohort=['strict_four'],ts_code=['S10'],signal_date=[day]))
    a=m.style_matches(frame,request)
    b=m.style_matches(frame.sample(frac=1,random_state=9),request)
    pd.testing.assert_frame_equal(a,b)
    assert a.matched.iloc[0] and a.max_rank_gap.iloc[0]<=.2
    assert 'S10' not in a[['control_0','control_1','control_2']].iloc[0].tolist()
    frame.loc[~frame.ts_code.eq('S10'),'industry']='B'
    assert not m.style_matches(frame,request).matched.iloc[0]


def test_missing_style_and_unknown_industry_do_not_create_fallback_peers():
    m=module();day=pd.Timestamp('2020-01-02').date()
    frame=pd.DataFrame(dict(ts_code=['A'],trade_date=[day],industry=[None],cash_hit=True,
        is_entry_eligible=True,is_tradable=True,research_eligible=True,strict_four=True,
        trend20=.1,vol20=.2,liquidity20=3.))
    request=pd.DataFrame(dict(cohort=['strict_four'],ts_code=['A'],signal_date=[day]))
    result=m.style_matches(frame,request)
    assert len(result)==1 and not result.matched.iloc[0]
