"""Read-only explanations for committed paper sessions, outside the frozen runner."""
from hashlib import sha256
from io import BytesIO
import json
import math

import pandas as pd


MARKET_FIELDS = {
    'above_ma20': 'above_ma20_ratio', 'prior_ma20': 'above_ma20_ratio_lag5',
    'above_ma60': 'above_ma60_ratio', 'advancers': 'advancer_ratio',
}
GATE_FLAGS = ('d17_market_day', 'strong_only_day')


def _checked_bytes(path, expected):
    content = path.read_bytes()
    if sha256(content).hexdigest() != expected:
        raise ValueError('daily snapshot hash mismatch')
    return content


def _screening(journal, day, payload):
    folder = journal.folder/'inputs'/day.isoformat()
    manifest = json.loads(_checked_bytes(folder/'inputs.json', payload['input_hashes'][day.isoformat()]))
    data = _checked_bytes(folder/'ranked.parquet', manifest['hashes']['ranked.parquet'])
    fields = ['trade_date', 'raw_hit', 'cash_hit', *GATE_FLAGS, *MARKET_FIELDS.values()]
    frame = pd.read_parquet(BytesIO(data), columns=fields)
    if frame.empty or not pd.to_datetime(frame.trade_date).dt.date.eq(day).all():
        raise ValueError('daily snapshot does not match settlement date')
    shared = frame[list(GATE_FLAGS)+list(MARKET_FIELDS.values())].drop_duplicates()
    if len(shared) != 1 or shared[list(GATE_FLAGS)].isna().any().any():
        raise ValueError('market snapshot is incomplete or inconsistent')
    row = shared.iloc[0]
    breadth, strong = (bool(row[name]) for name in GATE_FLAGS)
    values = {name: float(row[col]) if pd.notna(row[col]) and math.isfinite(row[col]) else None
              for name, col in MARKET_FIELDS.items()}
    raw = frame.raw_hit.eq(True)
    return int(raw.sum()), int((raw & frame.cash_hit.eq(True)).sum()), dict(
        passed=breadth or strong, breadth_rebound=breadth, strong_expansion_only=strong, **values)


def _decision(payload, market, raw, cash):
    if any(o['side']=='buy' for o in payload['orders']):
        return 'buy_queued'
    if payload.get('risk_halted'):
        return 'risk_halted'
    if market is None:
        return 'details_unavailable'
    if not market['passed']:
        return 'market_blocked'
    if not raw:
        return 'no_raw_signals'
    if not cash:
        return 'no_quality_signals'
    if not payload['signals']:
        return 'no_eligible_signals'
    return 'entry_not_queued'


def daily_log(journal, day):
    """Use only committed records. Missing evidence never becomes a no-signal claim."""
    if not (journal.folder/'freeze.json').is_file():
        raise KeyError(day)
    _, records, _ = journal._read()
    record = next((record for record in records if record['payload']['signal_date']==day.isoformat()), None)
    if record is None:
        raise KeyError(day)
    payload = record['payload']
    try:
        raw, cash, market = _screening(journal, day, payload)
    except (OSError, ValueError, KeyError, TypeError, ImportError):
        raw, cash, market = None, None, None
    return dict(day=day.isoformat(), recorded_at=record['recorded_at'], next_open=payload['next_open'],
                decision=_decision(payload,market,raw,cash), market=market,
                screening=dict(raw=raw,cash=cash,eligible=len(payload['signals'])),
                fills=payload['fills'], attempts=payload.get('decisions',[]), orders=payload['orders'])
