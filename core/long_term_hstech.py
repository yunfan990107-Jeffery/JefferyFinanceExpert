"""Valuation signals and receipt-based recycling for the approved HSTECH pool."""
from datetime import date, datetime, timedelta, timezone
import hashlib
import json
from math import isfinite

import requests
from core import long_term as ledger, long_term_policy as policy

SOURCE_URL="https://etf.whatsid.me/indices/valuation"
SOURCE_ID=policy.asset_rule('hstech')['source_id']
HISTORY_URL="https://etf.whatsid.me/api/valuation/history"
RESEARCH = ledger.ROOT / "投资管理与规划/研究/恒科低估买入估值修复退出-2026-11-12/资金来源对照/results.json"
_last_attempt={}
_errors={}


def evaluate(signal,now,rule=None):
    if rule is None:
        rule=policy.asset_rule('hstech')
    if not signal or signal.get('source_id')!=rule['source_id']:
        return 'verify'
    try:
        pe=float(signal['pe'])
        age=(now-date.fromisoformat(signal['date'])).days
    except (ValueError,TypeError,KeyError):
        return 'verify'
    if not isfinite(pe) or pe<=0 or not rule['signal_min_age_days']<=age<=rule['signal_max_age_days']:
        return 'verify'
    return 'buy' if pe<=rule['entry_pe'] else 'sell' if pe>=rule['exit_pe'] else 'hold'


def refresh():
    """Called on a page refresh, throttled; observation date never becomes fetch date."""
    key=str(ledger.DB)
    clock=datetime.now(timezone.utc)
    if clock-_last_attempt.get(key,clock-timedelta(days=1))<timedelta(hours=1):
        return
    _last_attempt[key]=clock
    try:
        response=requests.get(HISTORY_URL,timeout=5)
        response.raise_for_status()
        data=response.json()
        if (data.get('success') is not True or data.get('encoding')!='columnar-v1'
                or data['fields']['display_history']!=['pe','pb']):
            raise ValueError('估值接口口径变化')
        raw=data['display_history']['HSTECH']
        if len(raw['d'])!=len(raw['v'][0]):
            raise ValueError('估值接口长度不一致')
        samples=[]
        for i,pe in zip(raw['d'],raw['v'][0]):
            day=date.fromisoformat(data['calendar'][i])
            if day<=ledger.today() and pe is not None and isfinite(float(pe)) and float(pe)>0:
                samples.append((day,float(pe)))
        day,pe=max(samples)
        signal=dict(pe=pe,source=SOURCE_URL,source_id=policy.asset_rule('hstech')['source_id'],checked_at=clock.isoformat())
        with ledger.connection() as db:
            db.execute('INSERT OR REPLACE INTO manager_signals VALUES (?, ?, ?)',('hstech',day.isoformat(),json.dumps(signal)))
        _errors.pop(key,None)
    except (requests.RequestException,ValueError,KeyError,TypeError,IndexError):
        _last_attempt.pop(key,None)
        _errors[key]='本次估值获取失败，保留原缓存；日期过期后停止生成买卖建议。'


def sale_receipt(key,day,amount):
    """A confirmed net sale receipt creates a recycled budget, never an external flow."""
    flow_id='hstech-sale-'+hashlib.sha256(key.encode()).hexdigest()[:32]
    body=dict(kind='hstech_sale',amount=amount,allocations={'hstech':amount},kept=0,paused={})
    with ledger.connection() as db:
        db.execute('BEGIN IMMEDIATE')
        saved=db.execute('SELECT day,body FROM manager_plans WHERE flow_id=? AND batch=1',(flow_id,)).fetchone()
        if saved:
            saved_body=json.loads(saved['body'])
            if saved['day']==day.isoformat() and all(saved_body.get(field)==value for field,value in body.items()):
                return
            raise ValueError('同一卖出回单已登记，请核对原记录；不能重复增加回款。')
        day_text=day.isoformat()
        snapshot=db.execute('SELECT MAX(day) FROM snapshots WHERE day<=?', (day_text,)).fetchone()[0]
        observation=db.execute('SELECT day,body FROM manager_signals WHERE asset=? AND day<? ORDER BY day DESC LIMIT 1',
                               ('hstech',day_text)).fetchone()
        body.update(policy.plan_rules(('hstech',)), snapshot_day=snapshot)
        signal_day=None
        if observation:
            signal={**json.loads(observation['body']), 'date':observation['day']}
            if evaluate(signal,day,body['execution_rules']['hstech'])!='verify':
                signal_day=observation['day']
        body['signal_observation_days']={'hstech':signal_day}
        db.execute('INSERT INTO manager_plans VALUES (?,1,?,?,?,?)',
                   (flow_id,day_text,snapshot or '',ledger.today().isoformat(),json.dumps(body)))


def view(state,pending,signals):
    rule=policy.asset_rule('hstech')
    signal=signals.get('hstech')
    action=evaluate(signal,date.fromisoformat(state['today']),rule)
    snapshot=state['snapshots'][-1] if state['snapshots'] else None
    value=snapshot['values'].get('hstech') if snapshot else None
    holding_day=snapshot['date'] if value is not None else None
    observed=state['known_asset_valuations'].get('hstech')
    if observed and (holding_day is None or observed['date']>holding_day):
        value=observed['value']
        holding_day=observed.get('start_date',observed['date'])
    holding_stale=holding_day is None or (date.fromisoformat(state['today'])-date.fromisoformat(holding_day)).days>7
    return dict(action=action,entry_pe=rule['entry_pe'],exit_pe=rule['exit_pe'],target=rule['target'],rule=rule,
                core_cash_target=policy.asset_rule('cash')['target'],
                signal=signal,source=SOURCE_URL,source_id=rule['source_id'],max_age_days=rule['signal_max_age_days'],
                securities_value=value,sell_value=value if action=='sell' and value else 0,
                holding_date=holding_day,holding_stale=holding_stale,
                reserved_cash=sum(row['amount'] for row in pending if row['asset']=='hstech')/100,
                error=_errors.get(str(ledger.DB)),hard_cap=rule['hard_cap'])


def research():
    path=RESEARCH
    if not path.exists():
        return None
    raw=json.loads(path.read_text(encoding='utf-8'))
    records=[dict(raw['full'][key],name=name) for key,name in
             [('原组合','原配置：货基20%'),('货基减5','当前方案：货基15%＋恒科5%')]]
    return dict(start=records[0]['start'],end=records[0]['end'],records=records)
