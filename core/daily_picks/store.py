"""Immutable research snapshots plus a separately refreshable quote cache."""
import hashlib
import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

from core.daily_picks.models import DailyReport
from core.daily_picks.performance import HK, calculate_performance, positive

ROOT = Path(__file__).resolve().parents[2]
DEFAULT_DB = ROOT/'data/daily_picks.sqlite'


class PickStore:
    def __init__(self, path=DEFAULT_DB):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as db:
            db.executescript('''
                CREATE TABLE IF NOT EXISTS reports (
                    id TEXT PRIMARY KEY, report_date TEXT NOT NULL, revision INTEGER NOT NULL,
                    published_at TEXT NOT NULL, payload TEXT NOT NULL, UNIQUE(report_date,revision));
                CREATE TABLE IF NOT EXISTS bars (
                    ts_code TEXT NOT NULL, day TEXT NOT NULL, open REAL, close REAL,
                    adj_factor REAL, PRIMARY KEY(ts_code,day));
                CREATE TABLE IF NOT EXISTS calendar (day TEXT PRIMARY KEY,is_open INTEGER NOT NULL);
                CREATE TABLE IF NOT EXISTS state (key TEXT PRIMARY KEY,payload TEXT NOT NULL);
            ''')

    @contextmanager
    def connect(self):
        db = sqlite3.connect(self.path, timeout=15)
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

    def publish(self, report: DailyReport, now=None):
        now = (now or datetime.now(HK)).astimezone(HK)
        generated = report.generated_at.astimezone(HK)
        if generated > now or report.report_date > now.date() or generated.date() != report.report_date:
            raise ValueError('报告生成时间/日期无效或晚于实际发布时间')
        if report.market_as_of == now.date() and now.hour < 15:
            raise ValueError('当日收盘价格不能在收盘前发布')
        payload = report.model_dump(mode='json')
        encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True)
        key = hashlib.sha256(encoded.encode()).hexdigest()[:24]
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            exists = db.execute('SELECT * FROM reports WHERE id=?', (key,)).fetchone()
            if exists:
                return self._decode(exists)
            revision = db.execute('SELECT COALESCE(MAX(revision),0)+1 FROM reports WHERE report_date=?',
                                  (str(report.report_date),)).fetchone()[0]
            db.execute('INSERT INTO reports VALUES(?,?,?,?,?)',
                       (key, str(report.report_date), revision, now.isoformat(), encoded))
        return self.report(key)

    @staticmethod
    def _decode(row):
        report = json.loads(row['payload'])
        report.update(id=row['id'], revision=row['revision'], published_at=row['published_at'])
        for pick in report['candidates']:
            pick.update(id=f"{row['id']}-{pick['ts_code']}", published_at=row['published_at'])
        return report

    def history(self, limit=60, offset=0):
        with self.connect() as db:
            rows = db.execute('SELECT * FROM reports ORDER BY published_at DESC, revision DESC LIMIT ? OFFSET ?',
                              (min(max(limit,1),1000),max(offset,0))).fetchall()
        return [self._decode(row) for row in rows]

    def latest(self):
        return next(iter(self.history(1)), None)

    def report(self, key):
        with self.connect() as db:
            row = db.execute('SELECT * FROM reports WHERE id=?', (key,)).fetchone()
        if row is None:
            raise KeyError(key)
        return self._decode(row)

    def versions(self, key):
        report = self.report(key)
        with self.connect() as db:
            rows = db.execute('SELECT * FROM reports WHERE report_date=? ORDER BY revision DESC',
                              (report['report_date'],)).fetchall()
        return [self._decode(row) for row in rows]

    def records(self, query='', start=None, end=None, asset_type=None, status=None, limit=30, offset=0):
        """Search all dates before pagination; collapse revisions without erasing originals."""
        filters, params = [], []
        for column,operator,value in (('report_date','>=',start),('report_date','<=',end)):
            if value:
                filters.append(f'r.{column}{operator}?'); params.append(str(value))
        where = ''.join(' AND '+clause for clause in filters)
        with self.connect() as db:
            rows = db.execute('SELECT r.* FROM reports r WHERE NOT EXISTS '
                              '(SELECT 1 FROM reports newer WHERE newer.report_date=r.report_date '
                              'AND newer.revision>r.revision)'+where+
                              ' ORDER BY r.published_at DESC,r.revision DESC',params).fetchall()
        matched=[]
        query=query.strip().casefold()
        for row in rows:
            report=self._decode(row)
            if status and report['status'] != status:
                continue
            base=dict(report_id=report['id'],report_date=report['report_date'],revision=report['revision'],
                      published_at=report['published_at'],status=report['status'])
            if not report['candidates'] and not query and not asset_type:
                matched.append(dict(base,id=report['id']+'-empty',name='本期无标的',ts_code=None,
                                    asset_type=None,performance=None))
            for pick in report['candidates']:
                if asset_type and pick['asset_type'] != asset_type:
                    continue
                if query and query not in (pick['name']+' '+pick['ts_code']).casefold():
                    continue
                matched.append(dict(base,id=pick['id'],name=pick['name'],ts_code=pick['ts_code'],
                                    asset_type=pick['asset_type']))
        page=matched[offset:offset+limit]
        for item in page:
            if item['ts_code']:
                observation=self.performance(item['id'])
                item['performance']={key:observation[key] for key in ('reference','next_open','data_through','trigger_status')}
        return dict(items=page,total=len(matched),has_more=offset+limit<len(matched),offset=offset,limit=limit)

    def picks(self):
        with self.connect() as db:
            rows = db.execute('SELECT * FROM reports ORDER BY published_at').fetchall()
        return [pick for row in rows for pick in self._decode(row)['candidates']]

    def performance(self, key):
        report_key, sep, code = key.partition('-')
        report = self.report(report_key)
        pick = next((p for p in report['candidates'] if p['id'] == key), None)
        if not pick:
            raise KeyError(key)
        with self.connect() as db:
            bars = [dict(r) for r in db.execute('SELECT * FROM bars WHERE ts_code=? AND day>=? ORDER BY day',
                                               (code,pick['reference_date']))]
            sessions = [r['day'] for r in db.execute('SELECT day FROM calendar WHERE is_open=1 ORDER BY day')]
        return calculate_performance(pick, bars, sessions)

    def save_market(self, code, bars, calendar):
        with self.connect() as db:
            for day, is_open in calendar.items():
                db.execute('INSERT OR REPLACE INTO calendar VALUES(?,?)',(day,int(is_open)))
            for bar in bars:
                if not all(positive(bar.get(field)) for field in ('open','close')):
                    continue
                factor = bar.get('adj_factor')
                db.execute('INSERT OR REPLACE INTO bars VALUES(?,?,?,?,?)',
                           (code,bar['day'],bar['open'],bar['close'],factor if positive(factor) else None))

    def cached_window(self, code):
        with self.connect() as db:
            row = db.execute('SELECT MAX(day) AS latest, MIN(CASE WHEN adj_factor IS NULL THEN day END) AS missing '
                             'FROM bars WHERE ts_code=?',(code,)).fetchone()
        return dict(row)

    def state(self):
        with self.connect() as db:
            row = db.execute("SELECT payload FROM state WHERE key='sync'").fetchone()
        return json.loads(row[0]) if row else dict(status='not_started', message='等待首次行情跟踪')

    def set_state(self, payload):
        with self.connect() as db:
            db.execute("INSERT OR REPLACE INTO state VALUES('sync',?)",
                       (json.dumps(payload,ensure_ascii=False),))
