"""The independent, forward-only Strategy One paper ledger and read model."""
from datetime import datetime, time
import json
import math
import os
from pathlib import Path
from tempfile import NamedTemporaryFile
from zoneinfo import ZoneInfo

from core.quant.research.final_validation import DailyJournal, _digest


ROOT = Path(__file__).resolve().parents[2]
FOLDER = ROOT / 'data/quant/paper/strategy-one-d23-100k'
TZ = ZoneInfo('Asia/Shanghai')
INITIAL = 100_000.0
STRATEGY = 'D23'
SLIPPAGE_BP = 20
SCHEDULE = '18:30'
CLOSE_READY = time(15, 5)
OPEN = time(9, 30)


def local_now():
    return datetime.now(TZ)


def read_json(path):
    return json.loads(path.read_text(encoding='utf-8'))


def atomic_json(path, body):
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=path.parent, suffix='.tmp', mode='w', encoding='utf-8', delete=False) as stream:
        json.dump(body, stream, ensure_ascii=False, allow_nan=False, indent=2)
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(stream.name, path)


class PaperJournal(DailyJournal):
    """Single writer (the task), atomic publications, hash-linked read verification."""

    def initialize(self, *, now=None, runtime=None):
        if (self.folder/'freeze.json').exists():
            return self._read()[0]
        body = dict(frozen_at=(now or local_now()).isoformat(), config=dict(
            versions=[STRATEGY], initial_cash=INITIAL, slippage_bp=SLIPPAGE_BP,
            schedule=SCHEDULE, timezone=TZ.key, live_orders=False, runtime_hashes=runtime or {}))
        frozen = dict(body, sha256=_digest(body))
        atomic_json(self.folder/'freeze.json', frozen)
        return frozen

    def commit(self, payload, *, now=None):
        frozen, records, previous = self._read()
        if records and payload['signal_date'] == records[-1]['payload']['signal_date']:
            if _digest(payload) != _digest(records[-1]['payload']):
                raise ValueError('committed session changed')
            return False
        if records and payload['signal_date'] < records[-1]['payload']['signal_date']:
            raise ValueError('session dates must increase')
        recorded = (now or local_now()).astimezone(TZ)
        enrolled = datetime.fromisoformat(frozen['frozen_at'])
        signal = datetime.fromisoformat(payload['signal_date']).date()
        next_open = datetime.fromisoformat(payload['next_open'])
        if (signal < enrolled.astimezone(TZ).date() or next_open.date() <= signal
                or not max(enrolled, datetime.combine(signal, CLOSE_READY, TZ)) <= recorded < next_open):
            raise ValueError('record outside forward recording window')
        if payload['status'] != 'complete' or not payload['input_hashes']:
            raise ValueError('incomplete session cannot be committed')
        if not math.isfinite(payload['nav']) or payload['nav'] <= 0 or not math.isfinite(payload['cash']) or payload['cash'] < -1e-8:
            raise ValueError('invalid account totals')
        body = dict(version=STRATEGY, payload=payload, prospective=True,
                    recorded_at=recorded.isoformat(), previous_sha256=previous)
        atomic_json(self.folder/'records'/f'{len(records)+1:06d}_{STRATEGY}_{signal}.json',
                    dict(body, sha256=_digest(body)))
        return True


def select_session(calendar, now, enrolled, last_session):
    """Return the earliest unrecorded close still actionable before next open."""
    dates = sorted(set(calendar))
    local = now.astimezone(TZ)
    for day, following in zip(dates, dates[1:]):
        if day < enrolled.astimezone(TZ).date() or (last_session and day <= last_session):
            continue
        if local < datetime.combine(day, CLOSE_READY, TZ):
            return None
        if local >= datetime.combine(following, OPEN, TZ):
            raise ValueError(f'missed forward recording deadline: {day}')
        return day, following
    return None


def account_view(journal):
    status = journal.folder/'task.json'
    task = read_json(status) if status.exists() else dict(status='not_scheduled')
    if (journal.folder/'freeze.json').exists():
        frozen, records, _ = journal._read()
    else:
        frozen, records = {}, []
    rows = [r['payload'] for r in records]
    latest = rows[-1] if rows else {}
    nav = latest.get('nav', INITIAL)
    prev = rows[-2]['nav'] if len(rows) > 1 else INITIAL
    return dict(strategy=STRATEGY, initial_cash=INITIAL, nav=nav, cash=latest.get('cash', INITIAL),
                market_value=latest.get('market_value', 0), cash_receivable=latest.get('cash_receivable', 0),
                total_return=nav/INITIAL-1, daily_return=nav/prev-1 if rows else None,
                latest_session=latest.get('signal_date'), next_open=latest.get('next_open'),
                risk_halted=latest.get('risk_halted', False), frozen_at=frozen.get('frozen_at'),
                schedule=SCHEDULE, timezone=TZ.key, slippage_bp=SLIPPAGE_BP, live_orders=False, task=task,
                positions=latest.get('positions', []), orders=latest.get('orders', []),
                decisions=latest.get('decisions', []),
                fills=[fill for row in reversed(rows) for fill in row['fills']][:100],
                curve=[dict(day=row['signal_date'], nav=row['nav']) for row in rows])
