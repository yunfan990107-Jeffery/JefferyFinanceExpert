from datetime import date
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from api.long_term import router
from core import long_term, long_term_hstech, long_term_manager


def client(tmp_path,monkeypatch):
    monkeypatch.setattr(long_term,'DB',tmp_path/'ledger.sqlite')
    monkeypatch.setattr(long_term,'today',lambda:date(2026,11,30))
    app=FastAPI();app.include_router(router)
    return TestClient(app)


def test_approved_weights_and_conditional_salary_budget(tmp_path, monkeypatch):
    api=client(tmp_path,monkeypatch)
    state=api.get('/api/long-term').json()
    weights={a['id']:a['target'] for a in state['assets']}
    assert weights['cash']==15 and weights['hstech']==5 and sum(weights.values())==100
    assert weights['strategy']==12 and weights['nasdaq']==18
    guide=api.post('/api/long-term/allocation/guide',json={'kind':'salary','amount':20000,
        'arrival':'2026-11-30','values':{'cash':100000}}).json()
    assert guide['amounts']['hstech']>0
    assert abs(sum(guide['amounts'].values())+guide['unallocated_cash']-20000)<.01


def test_new_ledger_keeps_confirmed_targets_and_waits_for_entered_budget(tmp_path, monkeypatch):
    api=client(tmp_path,monkeypatch)
    state=api.get('/api/long-term').json()
    assert state['settings']['salary_amount']==0
    assert state['settings']['bonus_amount']==0
    targets={asset['id']:asset['target'] for asset in state['assets']}
    assert targets=={'nasdaq':18,'sp500':12,'us_dividend':10,'strategy':12,
                     'yangtze':4,'icbc':4,'gold':20,'cash':15,'hstech':5,'other_cn':0}
    assert state['policy']['bank_confirmed_on']=='2026-11-14'
    assert state['policy']['confirmed_on']=='2026-11-24'
    assert state['policy']['bank_asset']=='icbc'
    assert state['policy']['effective']=='2026-11-13'
    assert state['flows']==[] and state['snapshots']==[]
    assert state['manager']['bought']==0 and state['manager']['reserved']==0


def test_hstech_buy_gate_never_defaults_to_unconditional_monthly_buy(tmp_path,monkeypatch):
    client(tmp_path,monkeypatch)
    row={'asset':'hstech','amount':10000,'date':'2026-11-30','budget':10000,'paid':0}
    values=dict.fromkeys([*long_term.ASSETS,'hstech'],0);values['cash']=1000000
    status,amount=long_term_manager.classify(row,{}, {},set(),date(2026,11,30),True,values)
    assert amount==0 and '估值' in status


def test_hstech_valuation_boundaries_and_exit_without_new_funding(tmp_path,monkeypatch):
    api=client(tmp_path,monkeypatch)
    url='/api/long-term'
    api.put(url+'/asset-valuations/2026-11-30',json={'hstech':30000,'cash':100000})
    from core import long_term_hstech as tactical
    def signal(pe,day='2026-11-27'):
        long_term_manager.write_signal('hstech',date.fromisoformat(day),
            {'pe':pe,'source_id':tactical.SOURCE_ID,'source':tactical.SOURCE_URL})
    signal(22)
    card=api.get(url).json()['manager']['hstech']
    assert card['action']=='buy' and card['entry_pe']==22 and card['exit_pe']==25
    signal(23)
    assert api.get(url).json()['manager']['hstech']['action']=='hold'
    signal(25)
    card=api.get(url).json()['manager']['hstech']
    assert card['action']=='sell' and card['sell_value']==30000
    assert api.get(url).json()['flows']==[]
    signal(21,'2026-11-01')
    assert api.get(url).json()['manager']['hstech']['action']=='sell'


def test_sale_receipt_recycles_cash_once_without_external_income(tmp_path,monkeypatch):
    api=client(tmp_path,monkeypatch)
    url='/api/long-term'
    body={'date':'2026-11-30','amount':32000}
    path=url+'/manager/hstech/sales/receipt-1'
    assert api.put(path,json=body).status_code==200
    assert api.put(path,json=body).status_code==200
    state=api.get(url).json()
    assert state['flows']==[] and state['summary']['value'] is None
    assert state['manager']['hstech']['reserved_cash']==32000
    assert len([e for e in state['manager']['calendar'] if e['type']=='sell'])==1
    assert state['manager']['bought']==0
    assert api.put(path,json={**body,'amount':33000}).status_code==409
    api.put(url+'/snapshots/2025-11-30',json={'values':{'hstech':30000,'cash':100000}})
    api.put(url+'/snapshots/2026-11-30',json={'values':{'hstech':0,'cash':132000}})
    summary=api.get(url).json()['summary']
    assert summary['principal']==130000 and summary['gain']==2000


def test_stale_or_different_method_valuation_does_not_enable_buy(tmp_path,monkeypatch):
    api=client(tmp_path,monkeypatch)
    from core import long_term_hstech as tactical
    for day,source in [('2026-11-01',tactical.SOURCE_ID),('2026-11-27','different-provider')]:
        long_term_manager.write_signal('hstech',date.fromisoformat(day),{'pe':20,'source_id':source,'source':'test'})
        assert api.get('/api/long-term').json()['manager']['hstech']['action']=='verify'


def test_valid_long_receipt_id_can_be_used_for_the_next_buy(tmp_path,monkeypatch):
    api=client(tmp_path,monkeypatch)
    url='/api/long-term'
    key='a'*64
    assert api.put(url+'/manager/hstech/sales/'+key,json={'date':'2026-11-30','amount':32000}).status_code==200
    pending=api.get(url).json()['manager']['pending'][0]
    response=api.put(url+'/manager/fills/rebuy',json={'flow_id':pending['flow_id'],'batch':1,
        'asset':'hstech','date':'2026-11-30','amount':1000})
    assert response.status_code==200
    assert api.get(url).json()['manager']['hstech']['reserved_cash']==31000


def test_refresh_uses_weighted_history_and_preserves_observation_date(tmp_path,monkeypatch):
    api=client(tmp_path,monkeypatch)
    from core import long_term_hstech as tactical
    payload={'success':True,'encoding':'columnar-v1','fields':{'display_history':['pe','pb']},
        'calendar':['2026-11-20','2026-11-27','2099-01-01'],
        'display_history':{'HSTECH':{'d':[0,1,2],'v':[[23,21,1],[2,2,2]]}},
        'index_history':{'HSTECH':{'d':[0,1],'v':[[40,50],[2,2]]}}}
    monkeypatch.setattr(tactical.requests,'get',lambda *a,**k:SimpleNamespace(
        raise_for_status=lambda:None,json=lambda:payload))
    state=api.post('/api/long-term/manager/refresh',json={'refresh_valuation':True}).json()
    card=state['manager']['hstech']
    assert card['signal']['date']=='2026-11-27' and card['signal']['pe']==21
    assert card['signal']['source_id']==tactical.SOURCE_ID and card['action']=='buy'


@pytest.mark.skipif(not (long_term.RESEARCH.is_file() and long_term_hstech.RESEARCH.is_file()),
                    reason="本机缺少私有组合或恒科研究归档")
def test_current_research_is_the_approved_cash_source_not_the_nasdaq_source(tmp_path,monkeypatch):
    api=client(tmp_path,monkeypatch)
    study=api.get('/api/long-term/research').json()['current_hstech']
    assert study['end']=='2026-07-31'
    current=study['records'][1]
    assert abs(current['mwr']-.151614)<.000001
    assert round(current['principal'],2)==4634219.20


def test_exit_card_uses_newer_holding_observation_instead_of_an_old_snapshot(tmp_path,monkeypatch):
    api=client(tmp_path,monkeypatch)
    from core import long_term_hstech as tactical
    url='/api/long-term'
    api.put(url+'/snapshots/2026-11-29',json={'values':{'hstech':0,'cash':100000}})
    api.put(url+'/asset-valuations/2026-11-30',json={'hstech':30000})
    long_term_manager.write_signal('hstech',date(2026,11,27),
        {'pe':25,'source_id':tactical.SOURCE_ID,'source':tactical.SOURCE_URL})
    card=api.get(url).json()['manager']['hstech']
    assert card['securities_value']==card['sell_value']==30000
    assert card['holding_date']=='2026-11-30' and not card['holding_stale']
    api.put(url+'/asset-valuations/2026-11-30',json={'hstech':0})
    assert api.get(url).json()['manager']['hstech']['sell_value']==0
