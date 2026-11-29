"""Actual frozen providers/engine, with synthetic causal inputs, not return proof."""
from datetime import date, timedelta

import pandas as pd
import pytest


def inputs(days=23):
    dates=[d.date() for d in pd.bdate_range('2026-10-19',periods=days)]
    bars=pd.DataFrame([dict(ts_code='600000.SH',trade_date=d,open=10+i*.05,high=12.,low=9.,close=10+i*.05,
        pre_close=10.,volume_shares=1e7,amount_yuan=1e8,adj_factor=1.,continuous_close=10+i*.05,
        continuous_open=10+i*.05,continuous_high=12.,continuous_low=9.,up_limit=13.,down_limit=8.,
        limit_status='',is_suspended=False,is_tradable=True,is_entry_eligible=True,is_st_approx=False,
        ordinal=200+i,ma5=9.9,ma20=9.8,ma_cross=i==2,ind_ma=i==2,atr14=.1)
        for i,d in enumerate(dates)])
    ranked=pd.DataFrame([dict(ts_code='600000.SH',trade_date=dates[0],entry_hit=True,rank_score=1.)])
    return dates,bars,ranked


def test_paper_captures_last_day_order_before_any_future_bar_is_supplied():
    from core.quant.research.strategy_one_paper import replay
    dates,bars,ranked=inputs()
    first=replay('D23',bars.iloc[:1],ranked,set(),pd.DataFrame(),20)
    assert len(first[dates[0]]['orders'])==1
    assert first[dates[0]]['fills']==[]
    second=replay('D23',bars.iloc[:2],ranked,set(),pd.DataFrame(),20)
    assert first[dates[0]]==second[dates[0]]
    assert second[dates[1]]['fills'][0]['side']=='buy'
    assert second[dates[1]]['fills'][0]['quantity']>0


def test_paper_actual_ma_add_and_original_holding_clock_exit():
    from core.quant.research.strategy_one_paper import replay
    dates,bars,ranked=inputs()
    actual=replay('MA5_20',bars,ranked,set(),pd.DataFrame(),20)
    assert any(x['reason'].startswith('d50_add_') for x in actual[dates[3]]['fills'])
    sells=[(d,x) for d,row in actual.items() for x in row['fills'] if x['side']=='sell']
    assert sells[0][0]==dates[21]
    assert sells[0][1]['reason']=='max_holding'
    assert actual[dates[21]]['positions']==[]
    assert actual[dates[21]]['cash']==pytest.approx(actual[dates[21]]['nav'])


def test_paper_locked_open_is_rejected_and_not_filled_later():
    from core.quant.research.strategy_one_paper import replay
    dates,bars,ranked=inputs(3)
    bars.loc[1,'up_limit']=bars.loc[1,'open']
    actual=replay('D23',bars,ranked,set(),pd.DataFrame(),20)
    assert actual[dates[1]]['fills']==[]
    assert actual[dates[1]]['decisions'][0]['reject_reason']=='limit_locked'
    assert actual[dates[2]]['fills']==[]


def test_paper_persistent_exit_waits_for_unlocked_open():
    from core.quant.research.strategy_one_paper import replay
    dates,bars,ranked=inputs()
    bars.loc[21,'down_limit']=bars.loc[21,'open']
    actual=replay('D23',bars,ranked,set(),pd.DataFrame(),20)
    assert actual[dates[21]]['fills']==[]
    assert actual[dates[21]]['decisions'][0]['reject_reason']=='limit_locked'
    assert actual[dates[22]]['fills'][0]['side']=='sell'


def test_backfill_observation_cannot_backfill_fills_or_account_profit(tmp_path):
    from core.quant.research.strategy_one_paper import append_observation
    from core.quant.research.final_validation import DailyJournal
    journal=DailyJournal(tmp_path)
    journal.freeze({'versions':['D23','MA5_20']},now='2026-10-20T08:00:00+08:00')
    dates,bars,ranked=inputs(1)
    append_observation(journal,bars,ranked,set(),pd.DataFrame(),dates[0],
        '2026-10-20T09:30:00+08:00',{'x':'abc'},now='2026-10-20T17:00:00+08:00')
    _,records,_=journal._read()
    assert journal.verify()['prospective_records']==0
    assert len(records[0]['payload']['proposed_orders'])==1
    assert records[0]['payload']['orders']==records[0]['payload']['fills']==[]
    assert records[0]['payload']['nav']==records[0]['payload']['cash']==1e6


def test_paper_refuses_future_rows_and_preclose_record(tmp_path):
    from core.quant.research.strategy_one_paper import append_replay
    from core.quant.research.final_validation import DailyJournal
    journal=DailyJournal(tmp_path)
    journal.freeze({'versions':['D23','MA5_20']},now='2026-10-19T08:00:00+08:00')
    dates,bars,ranked=inputs(3)
    with pytest.raises(ValueError,match='15:05'):
        append_replay(journal,{},bars.iloc[:1],ranked,set(),pd.DataFrame(),dates[0],
                      '2026-10-20T09:30:00+08:00',{'x':'abc'},now='2026-10-19T14:00:00+08:00')
    with pytest.raises(ValueError,match='range'):
        append_replay(journal,{},bars,ranked,set(),pd.DataFrame(),dates[0],
                      '2026-10-20T09:30:00+08:00',{'x':'abc'},now='2026-10-19T17:00:00+08:00')


def test_account_starts_on_first_available_record_but_never_skips_middle_sessions():
    from core.quant.research.strategy_one_paper import expected_sessions
    class Repo:
        def load_trade_dates(self,start,end):
            return [d.date() for d in pd.bdate_range(start,end)]
    floor=date(2026,10,19);first=date(2026,10,21)
    assert expected_sessions(Repo(),floor,first,[])==[first]
    records=[dict(version=v,prospective=True,payload={'signal_date':str(first)}) for v in ('D23','MA5_20')]
    assert expected_sessions(Repo(),floor,date(2026,10,22),records)==[first,date(2026,10,22)]
    with pytest.raises(ValueError,match='missing paper session'):
        expected_sessions(Repo(),floor,date(2026,10,23),records)


def test_readiness_missing_data_blocks_instead_of_writing_no_signal():
    from core.quant.research.strategy_one_paper import readiness
    class Repo:
        def data_version(self): return '20260929'
        def load_trade_dates(self,*args): return []
    state=readiness(Repo(),date(2026,10,19))
    assert state['ready'] is False
    assert state['status']=='waiting_for_data_or_calendar'


def test_append_replay_detects_prior_change_and_missing_session(tmp_path):
    from core.quant.research.strategy_one_paper import append_replay
    from core.quant.research.final_validation import DailyJournal
    journal=DailyJournal(tmp_path)
    journal.freeze({'versions':['D23','MA5_20']},now='2026-10-19T08:00:00+08:00')
    dates,bars,ranked=inputs(3)
    history={}
    append_replay(journal,history,bars.iloc[:1],ranked,set(),pd.DataFrame(),
                  dates[0],'2026-10-20T09:30:00+08:00',{'x':'abc'},now='2026-10-19T17:00:00+08:00')
    assert journal.verify()['records']==2
    append_replay(journal,history,bars.iloc[:2],ranked,set(),pd.DataFrame(),
                  dates[1],'2026-10-21T09:30:00+08:00',{'x':'def'},now='2026-10-20T17:00:00+08:00')
    assert journal.verify()['records']==4
    changed=ranked.copy();changed['entry_hit']=False
    with pytest.raises(ValueError,match='prior.*drift'):
        append_replay(journal,history,bars,changed,set(),pd.DataFrame(),dates[2],
                      '2026-10-22T09:30:00+08:00',{'x':'ghi'},now='2026-10-21T17:00:00+08:00')
