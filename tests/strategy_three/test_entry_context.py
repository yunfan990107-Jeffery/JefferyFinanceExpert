import importlib
from datetime import date
import duckdb
import pandas as pd
import pytest


def module():
    try:
        return importlib.import_module('core.strategy_three.entry_context')
    except ModuleNotFoundError:
        pytest.fail('entry context not implemented')


def fixture():
    con = duckdb.connect()
    dates = [date(2020, 1, 2), date(2020, 1, 3)]
    bars = pd.DataFrame([dict(ts_code=f'{i:06d}.SH', trade_date=d, is_entry_eligible=i!=6,
        is_tradable=True, continuous_close=10., strict_four=i==5, legacy_v2=i==5) for d in dates for i in range(7)])
    vals = bars[['ts_code','trade_date']].assign(pb=[7-i for _ in dates for i in range(7)])
    fina = pd.DataFrame([dict(ts_code=f'{i:06d}.SH', ann_date=date(2019,12,1), end_date=date(2019,9,30),
                             update_flag='0', q_ocf_to_sales=1.) for i in range(7)])
    members = pd.DataFrame([dict(ts_code=f'{i:06d}.SH', index_code='A', in_date=date(2010,1,1),
                                 out_date=date(2025,1,1)) for i in range(7)])
    for name, frame in [('bars',bars),('raw_daily_valuation',vals),('raw_fina_indicator',fina),('raw_industry_member',members)]:
        con.register(name, frame)
    return con, bars, fina, members


def test_cash_rank_uses_full_positive_cash_universe_not_only_b1():
    m = module(); con, _, _, _ = fixture()
    try:
        out = m.cash_context(con, date(2020,1,2), date(2020,1,3))
        row = out.loc[out.ts_code.eq('000005.SH')].iloc[0]
        assert row.cash_hit and row.cash_rank == 1 and row.industry_size == 6
        assert out.loc[out.ts_code.eq('000004.SH'),'cash_rank'].iloc[0] == pytest.approx(.8)
        assert len(out)==14 and not out.loc[out.ts_code.eq('000006.SH'),'cash_hit'].any()
    finally: con.close()


def test_announcement_strict_before_and_unknown_industry_never_pass():
    m=module(); con,bars,fina,members=fixture()
    future=fina.iloc[[5]].copy();future['ann_date']=date(2020,1,2);future['q_ocf_to_sales']=-1.
    con.register('raw_fina_indicator',pd.concat([fina,future]))
    members=members.loc[~members.ts_code.eq('000004.SH')]
    con.register('raw_industry_member',members)
    try:
        out=m.cash_context(con,date(2020,1,2),date(2020,1,3))
        stock=out.loc[out.ts_code.eq('000005.SH')].sort_values('trade_date')
        assert stock.iloc[0].q_ocf_to_sales==1 and stock.iloc[1].q_ocf_to_sales==-1
        assert not stock.iloc[1].cash_hit
        assert not out.loc[out.ts_code.eq('000004.SH'),'cash_hit'].any()
    finally: con.close()


def test_stale_financial_and_out_date_boundary():
    m=module(); con,bars,fina,members=fixture()
    fina.loc[0,'ann_date']=date(2010,1,1)
    con.register('raw_fina_indicator',fina)
    members.loc[5,'out_date']=date(2020,1,3)
    con.register('raw_industry_member',members)
    try:
        out=m.cash_context(con,date(2020,1,2),date(2020,1,3))
        assert not out.loc[out.ts_code.eq('000000.SH'),'cash_hit'].any()
        assert pd.isna(out.loc[out.ts_code.eq('000005.SH')].iloc[1].industry)
    finally: con.close()


def test_market_change_uses_complete_calendar_not_five_observed_rows():
    m=module(); dates=list(pd.bdate_range('2020-01-01',periods=8).date)
    raw=pd.DataFrame(dict(trade_date=dates,above_ma20_ratio=[.1,.2,.3,.4,.5,.6,.7,.8],
                         above_ma60_ratio=.3,advancer_ratio=.5))
    result=m.market_context(raw,dates)
    assert not result.market_a.iloc[:5].any() and result.market_a.iloc[5:].all()
    missing=m.market_context(raw.drop(index=0),dates)
    assert not missing.market_a.iloc[5] and missing.market_a.iloc[6]
    raw.loc[0,'advancer_ratio']=.9
    assert m.market_context(raw,dates).market_b.iloc[0]


def test_matching_uses_same_industry_gate_and_excludes_every_b1():
    m=module(); con,bars,_,_=fixture()
    try:
        context=m.cash_context(con,date(2020,1,2),date(2020,1,3))
        universe=bars.merge(context,on=['ts_code','trade_date']).assign(market_hit=True)
        a=m.match_controls(universe)
        b=m.match_controls(universe.sample(frac=1,random_state=5))
        pd.testing.assert_frame_equal(a,b)
        base=a.loc[a.group.eq('baseline')]
        assert base.matched.all() and len(base)==4
        assert not base[['control_0','control_1','control_2']].eq('000005.SH').any().any()
        assert not a.loc[a.group.eq('cash'),'matched'].any()
    finally: con.close()


def test_future_financial_rows_and_same_date_ties_are_causal_and_deterministic():
    m=module();con,_,fina,_=fixture()
    try:
        before=m.cash_context(con,date(2020,1,2),date(2020,1,3))
        future=fina.copy();future['ann_date']=date(2022,1,1);future['q_ocf_to_sales']=-100.
        con.register('raw_fina_indicator',pd.concat([future,fina]).sample(frac=1,random_state=4))
        pd.testing.assert_frame_equal(before,m.cash_context(con,date(2020,1,2),date(2020,1,3)))
        new=fina.iloc[[0]].copy();new['end_date']=date(2019,12,1);new['q_ocf_to_sales']=-1.
        con.register('raw_fina_indicator',pd.concat([fina,new]))
        after=m.cash_context(con,date(2020,1,2),date(2020,1,3))
        assert after.loc[after.ts_code.eq('000000.SH'),'q_ocf_to_sales'].eq(-1).all()
    finally: con.close()
