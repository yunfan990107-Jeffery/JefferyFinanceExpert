"""Scheduled paper job. Tushare + local rules only; never sends orders."""
import argparse
from contextlib import contextmanager
from datetime import date, datetime, timedelta
import json
import os

from dotenv import load_dotenv

from core.paper_trading.account import (CLOSE_READY, FOLDER, ROOT, TZ, PaperJournal, account_view,
                                       atomic_json, local_now, read_json, select_session)
from core.paper_trading.execution import runtime_hashes, snapshot_and_commit
from core.quant.config import QuantSettings
from core.quant.context.builder import ContextBuilder
from core.quant.data.repository import QuantRepository
from core.quant.data.sync_service import SyncService
from core.quant.data.tushare_provider import TushareProvider


BASE_COVERAGE = date(2026, 8, 27)  # last full historical validation session, never a paper session


@contextmanager
def job_lock(folder):
    folder.mkdir(parents=True, exist_ok=True)
    with (folder/'job.lock').open('a+b') as lock:
        if os.name == 'nt':
            import msvcrt
            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield  # closing the handle releases the lock even after a crash


def update_status(journal, state, **fields):
    body = dict(status=state, checked_at=local_now().isoformat(), **fields)
    atomic_json(journal.folder/'task.json', body)
    print(json.dumps(body, ensure_ascii=False), flush=True)


def calendar_for(provider, start, end):
    frame = provider.trade_calendar(start, end)
    if frame.empty:
        raise ValueError('交易日历未返回')
    full = {start+timedelta(days=i) for i in range((end-start).days+1)}
    dates = []
    for exchange in ('SSE','SZSE'):
        segment = frame[frame.exchange == exchange]
        if set(segment.cal_date) != full:
            raise ValueError('交易日历日期不完整')
        dates.append(set(segment.loc[segment.is_open.astype(int).eq(1),'cal_date']))
    if dates[0] != dates[1]:
        raise ValueError('沪深交易日历不一致')
    return frame, sorted(dates[0])


def sync_inputs(journal, settings, provider, calendar_frame, day, active_codes):
    cursor_path = journal.folder/'data_cursor.json'
    cursor = date.fromisoformat(read_json(cursor_path)['data_through']) if cursor_path.exists() else BASE_COVERAGE
    start = cursor + timedelta(days=1)
    repo = QuantRepository(settings.db_path)
    try:
        repo.initialize()
        repo.upsert_frame('trade_calendar', calendar_frame)
        sync = SyncService(provider, repo)
        if start <= day:
            update_status(journal, 'syncing', stage='行情和估值', session=str(day))
            sync.backfill(start, day)
            sync.sync_daily_valuation(start, day)
            expected = set(repo.load_trade_dates(start, day))
            if expected - repo.completed_partition_dates(start, day) or expected - repo.completed_endpoint_dates('valuation_partition', start, day):
                raise ValueError('量化日线或估值分区未齐')
            update_status(journal, 'syncing', stage='行业与财务公告', session=str(day))
            industries = sync.sync_industry_metadata()
            if not industries['member_rows']:
                raise ValueError('行业成分同步未返回数据')
            sync.sync_financial_announcements(start, day, progress=lambda i,n,_: (
                update_status(journal, 'syncing', stage=f'财务公告 {i}/{n}', session=str(day))
                if i % 250 == 0 or i == n else None))
            update_status(journal, 'syncing', stage='市场宽度', session=str(day))
            ContextBuilder(repo).build(day, day)
            if repo.load_market_states(day, day, 'market.v1').empty:
                raise ValueError('大盘环境数据未生成')
            atomic_json(cursor_path, dict(data_through=str(day)))
        for code in sorted(active_codes):
            # Refresh dividend entitlements for holdings and orders that can fill today.
            frame = sync._corporate_actions_in_window(provider.dividends(code), day-timedelta(days=730), day)
            repo.upsert_frame('raw_dividend', frame)
    finally:
        repo.close()


def run(journal, *, bootstrap=False):
    frozen, records, _ = journal._read()
    if frozen['config']['runtime_hashes'] != runtime_hashes():
        update_status(journal, 'paused', detail='冻结策略代码变更，停止记账')
        return 2
    settings = QuantSettings.from_env()
    provider = TushareProvider(settings.tushare_token, calls_per_minute=settings.calls_per_minute)
    now = local_now()
    enrolled = datetime.fromisoformat(frozen['frozen_at']).astimezone(TZ)
    last = records[-1]['payload'] if records else {}
    last_day = date.fromisoformat(last['signal_date']) if last else None
    frame, dates = calendar_for(provider, min(BASE_COVERAGE, enrolled.date()), now.date()+timedelta(days=20))
    try:
        selected = select_session(dates, now, enrolled, last_day)
    except ValueError as error:
        update_status(journal, 'paused', detail=str(error))
        return 2
    if selected is None and not bootstrap:
        upcoming = next((d for d in dates if d >= now.date() and (last_day is None or d > last_day)), None)
        update_status(journal, 'waiting_session', next_session=str(upcoming) if upcoming else None)
        return 0
    if selected:
        day, following = selected
    else:
        # A one-time historical data warm-up. Never opens an account day or books a fill.
        day = max(d for d in dates if datetime.combine(d, CLOSE_READY, TZ) <= now)
        following = None
    codes = {x['ts_code'] for key in ('positions','orders') for x in last.get(key, [])}
    sync_inputs(journal, settings, provider, frame, day, codes)
    if following is None:
        update_status(journal, 'waiting_session', data_through=str(day),
                      next_session=str(next(d for d in dates if d > day)))
        return 0
    update_status(journal, 'calculating', session=str(day), data_through=str(day))
    snapshot_and_commit(journal, settings, day, following, frozen, records)
    update_status(journal, 'complete', session=str(day), next_session=str(following), data_through=str(day))
    return 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('command', choices=['initialize','status','daily','bootstrap'])
    args = parser.parse_args()
    os.chdir(ROOT)
    load_dotenv(ROOT/'.env')
    journal = PaperJournal(FOLDER)
    if args.command == 'status':
        print(json.dumps(account_view(journal), ensure_ascii=False, indent=2))
        return 0
    try:
        with job_lock(journal.folder):
            if args.command == 'initialize':
                journal.initialize(runtime=runtime_hashes())
                return 0
            try:
                return run(journal, bootstrap=args.command == 'bootstrap')
            except Exception as error:
                message = str(error)
                token = os.environ.get('TUSHARE_TOKEN')
                update_status(journal, 'waiting_data', detail=(message.replace(token, '[redacted]') if token else message)[:400])
                return 1
    except OSError as error:
        print(f'paper job unavailable: {type(error).__name__} ({error.errno})', flush=True)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
