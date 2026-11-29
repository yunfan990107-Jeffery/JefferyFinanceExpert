from datetime import date, datetime
import hashlib
import json

import pandas as pd
import pytest

from core.paper_daily_log import daily_log
from core.paper_trading.account import PaperJournal


def add_day(journal, day, *, market=False, qualified=False, risk=False, fills=(), attempts=(), orders=()):
    stamp = f'2026-11-{day:02}'
    inputs = journal.folder/'inputs'/stamp
    inputs.mkdir(parents=True)
    ranked = inputs/'ranked.parquet'
    pd.DataFrame(dict(trade_date=[date(2026,11,day)]*3, raw_hit=[True,True,False],
                      cash_hit=[qualified,False,None], d17_market_day=[market]*3, strong_only_day=[False]*3,
                      above_ma20_ratio=[.36]*3, above_ma20_ratio_lag5=[.39]*3,
                      above_ma60_ratio=[.24]*3, advancer_ratio=[.38]*3)).to_parquet(ranked)
    manifest = inputs/'inputs.json'
    manifest.write_text(json.dumps({'hashes':{'ranked.parquet':hashlib.sha256(ranked.read_bytes()).hexdigest()}}))
    journal.commit(dict(signal_date=stamp, next_open=f'2026-11-{day+1:02}T09:30:00+08:00',
                        status='complete', input_hashes={stamp:hashlib.sha256(manifest.read_bytes()).hexdigest()},
                        signals=[{'ts_code':'600000.SH'}] if market and qualified else [],
                        orders=list(orders), decisions=list(attempts), fills=list(fills), positions=[],
                        risk_halted=risk, nav=100000, cash=100000),
                   now=datetime.fromisoformat(stamp+'T18:30:00+08:00'))
    return ranked


@pytest.fixture
def journal(tmp_path):
    j = PaperJournal(tmp_path)
    j.initialize(now=datetime.fromisoformat('2026-11-07T18:00:00+08:00'))
    return j


def test_empty_trading_day_explains_market_gate_without_rewriting_history(journal):
    add_day(journal,9,qualified=True)
    before = journal.verify()
    log = daily_log(journal,date(2026,11,9))
    assert log['decision'] == 'market_blocked'
    assert log['screening'] == {'raw':2,'cash':1,'eligible':0}
    assert log['market']['above_ma20'] == .36
    assert log['fills'] == log['attempts'] == log['orders'] == []
    assert journal.verify() == before


def test_historical_day_keeps_its_actions_and_next_open(journal):
    add_day(journal,9,market=True,qualified=True,orders=[dict(side='buy',ts_code='600000.SH',quantity=100)])
    add_day(journal,10,market=True,qualified=True,risk=True,
            fills=[dict(side='sell',ts_code='600001.SH',quantity=100)],
            attempts=[dict(side='buy',ts_code='600000.SH',status='rejected',reject_reason='limit_locked')])
    first = daily_log(journal,date(2026,11,9))
    second = daily_log(journal,date(2026,11,10))
    assert first['decision'] == 'buy_queued' and first['next_open'].startswith('2026-11-10')
    assert second['decision'] == 'risk_halted'
    assert second['fills'][0]['side'] == 'sell' and second['attempts'][0]['reject_reason'] == 'limit_locked'


def test_corrupt_or_missing_snapshot_is_not_reported_as_zero_signals(journal):
    path = add_day(journal,9,qualified=True)
    path.write_bytes(b'invalid')
    log = daily_log(journal,date(2026,11,9))
    assert log['decision'] == 'details_unavailable'
    assert log['market'] is None and log['screening']['raw'] is None
    assert log['screening']['eligible'] == 0
    with pytest.raises(KeyError):
        daily_log(journal,date(2026,11,10))
