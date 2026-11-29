from datetime import date
from core import long_term_manager as manager


def test_weekly_gold_preserves_cents_and_starts_after_release():
    rows=manager.gold_schedule(date(2026,11,30),708405)
    assert [x['date'] for x in rows]==['2026-12-02','2026-12-09','2026-12-16','2026-12-23','2026-12-30']
    assert sum(x['amount'] for x in rows)==708405
    assert max(x['amount'] for x in rows)-min(x['amount'] for x in rows)<=1


def test_gold_calendar_month_uses_only_remaining_wednesdays():
    rows=manager.gold_schedule(date(2026,11,24),10001)
    assert rows==[dict(date='2026-11-25',amount=10001)]


def test_gold_pending_only_releases_due_weekly_budget():
    row=dict(asset='gold',date='2026-11-01',budget=100000,paid=0,amount=100000)
    status,amount=manager.classify(row,{}, {},set(),date(2026,11,10),True,{'gold':0,'cash':1000000})
    assert amount==25000
    assert '周投' in status
    row.update(paid=25000,amount=75000)
    _,amount=manager.classify(row,{}, {},set(),date(2026,11,10),True,{'gold':0,'cash':1000000})
    assert amount==0


def test_gold_weekly_does_not_bypass_unverified_snapshot():
    row=dict(asset='gold',date='2026-11-01',budget=100000,paid=0,amount=100000)
    assert manager.classify(row,{}, {},set(),date(2026,11,10),False,{})[1]==0


def test_hstech_weekly_requires_both_valuation_and_weekly_amount():
    from core.long_term_hstech import SOURCE_ID
    row=dict(asset='hstech',date='2026-11-01',budget=100000,paid=0,amount=100000)
    signal={'date':'2026-11-06','pe':20,'source_id':SOURCE_ID}
    args=({},set(),date(2026,11,10),True,{'hstech':0,'cash':1000000})
    _,amount=manager.classify(row,{'hstech':signal},*args)
    assert amount==25000
    signal['pe']=23
    assert manager.classify(row,{'hstech':signal},*args)[1]==0
    signal['pe']=20
    assert manager.classify(row,{'hstech':signal},{'hstech':'2026-11-06'},set(),date(2026,11,10),True,{'cash':1000000})[1]==0
