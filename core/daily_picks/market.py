"""Small, incremental Tushare quote refresh. No LLM and no orders."""
import os
from datetime import date, datetime, timedelta

from core.daily_picks.performance import HK, positive
from core.quant.data.tushare_provider import TushareProvider


class TrackingProvider(TushareProvider):
    def calendar(self, start, end):
        frame = self._call('trade_cal', exchange='SSE', start_date=start.strftime('%Y%m%d'),
                           end_date=end.strftime('%Y%m%d'), fields='cal_date,is_open')
        return {str(r.cal_date):bool(int(r.is_open)) for r in frame.itertuples()}

    def history(self, code, kind, start, end):
        rows = []
        # Keep each query below both fund_adj (2000) and fund_daily (5000) row limits.
        while start <= end:
            stop = min(end, start+timedelta(days=365))
            params = dict(ts_code=code, start_date=start.strftime('%Y%m%d'), end_date=stop.strftime('%Y%m%d'))
            prices = self._call('fund_daily' if kind == 'etf' else 'daily',
                                fields='ts_code,trade_date,open,close', **params)
            factors = self._call('fund_adj' if kind == 'etf' else 'adj_factor',
                                 fields='ts_code,trade_date,adj_factor', **params)
            factor_map = {str(r.trade_date):float(r.adj_factor) for r in factors.itertuples()}
            seen = set()
            for row in prices.itertuples():
                day = str(row.trade_date)
                if row.ts_code != code or day in seen or not str(start) <= day <= str(stop):
                    raise ValueError('行情返回代码、日期或去重校验失败')
                seen.add(day)
                rows.append(dict(day=day, open=float(row.open), close=float(row.close),
                                 adj_factor=factor_map.get(day)))
            start = stop+timedelta(days=1)
        return rows


def _safe_error(error):
    text = str(error)
    token = os.environ.get('TUSHARE_TOKEN')
    return text.replace(token,'***')[:700] if token else text[:700]


def refresh(store, provider=None, now=None):
    now = (now or datetime.now(HK)).astimezone(HK)
    status = dict(status='syncing', checked_at=now.isoformat(), message='正在更新推荐行情', errors=[])
    picks = store.picks()
    if not picks:
        status.update(status='empty', message='暂无已发布推荐，无需拉取行情')
        store.set_state(status)
        return status
    store.set_state(status)
    try:
        provider = provider or TrackingProvider()
        first = min(date.fromisoformat(p['reference_date']) for p in picks)
        end = now.date() if now.hour >= 18 else now.date()-timedelta(days=1)
        calendar_end = now.date()+timedelta(days=35)
        calendar = provider.calendar(first, calendar_end)
        expected = {(first+timedelta(days=i)).isoformat() for i in range((calendar_end-first).days+1)}
        if set(calendar) != expected:
            raise ValueError('交易日历日期不完整，不能确定下一交易日')
        store.save_market('',[],calendar)
        sessions = [d for d,opened in calendar.items() if opened and d <= str(end)]
        status['expected_through'] = max(sessions,default=None)
        by_code = {}
        for pick in picks:
            code = pick['ts_code']
            if code in by_code and by_code[code]['asset_type'] != pick['asset_type']:
                raise ValueError('同一代码的资产类型不一致')
            if code not in by_code or pick['reference_date'] < by_code[code]['reference_date']:
                by_code[code] = pick
        status['codes'] = len(by_code)
        status['rows'] = 0
        for code,pick in by_code.items():
            try:
                earliest = date.fromisoformat(pick['reference_date'])
                cached = store.cached_window(code)
                start = max(earliest,date.fromisoformat(cached['latest'])-timedelta(days=7)) if cached['latest'] else earliest
                if cached['missing']:
                    start = min(start,date.fromisoformat(cached['missing']))
                bars = provider.history(code,pick['asset_type'],start,end) if start <= end else []
                store.save_market(code,bars,{})
                status['rows'] += len(bars)
                window = store.cached_window(code)
                if not window['latest'] or window['latest'] < (status['expected_through'] or str(earliest)):
                    status['errors'].append(f'{code}：最新报价缺失，可能停牌或接口未齐')
                if any(not positive(row.get('adj_factor')) for row in bars):
                    status['errors'].append(f'{code}：部分复权因子缺失，对应收益留空')
            except Exception as error:
                status['errors'].append(f'{code}：{_safe_error(error)}')
        status.update(status='partial' if status['errors'] else 'complete',
                      message='部分行情不可用，已保留可用数据' if status['errors'] else '推荐行情更新完成')
    except Exception as error:
        status.update(status='failed',message=_safe_error(error))
    store.set_state(status)
    return status
