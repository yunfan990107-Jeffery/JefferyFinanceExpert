"""Read-only, exact-identity OHLCV for published recommendations.

Chart prices deliberately remain unadjusted at both sources. No research/model
calls or writes to the recommendation ledger are made here.
"""
from datetime import date, datetime, timedelta
import json
import os
from pathlib import Path
import re
import sqlite3
import time

import numpy as np
import pandas as pd

from core.quant.data.repository import QuantRepository
from core.quant_quote_reader import load_raw_stock_bars
from core.research_zg import build_zg_bundle, prepare_zg_frame

ROOT = Path(__file__).resolve().parents[2]


class OnDemandChartProvider:
    """One bounded Tushare request, with no retry loop or price adjustment."""
    def history(self, code, kind, start, end):
        token = os.environ.get('TUSHARE_TOKEN')
        if not token:
            raise ValueError('行情凭据未配置')
        import tushare
        client = tushare.pro_api(token, timeout=12)
        return client.query('fund_daily' if kind == 'etf' else 'daily', ts_code=code,
                            start_date=start.strftime('%Y%m%d'), end_date=end.strftime('%Y%m%d'),
                            fields='ts_code,trade_date,open,high,low,close,vol,amount')


class RecommendationChartStore:
    def __init__(self, database=ROOT/'data/quant/quant.duckdb', cache_path=ROOT/'data/daily_picks_charts',
                 provider_factory=OnDemandChartProvider, today=date.today):
        self.database = Path(database)
        self.cache_path = Path(cache_path)
        self.provider_factory = provider_factory
        self.today = today
        self._failures = {}

    @staticmethod
    def _validated(frame, code, end):
        if frame is None or frame.empty:
            return pd.DataFrame()
        if 'ts_code' not in frame or not frame['ts_code'].eq(code).all():
            raise ValueError('行情代码不一致')
        frame = frame.rename(columns={'trade_date':'date','vol':'volume'}).copy()
        required = ['date','open','high','low','close','volume']
        if not set(required).issubset(frame):
            raise ValueError('OHLCV 不完整')
        frame['date'] = pd.to_datetime(frame['date'],errors='raise')
        if frame['date'].isna().any() or frame['date'].duplicated().any() or (frame['date'].dt.date > end).any():
            raise ValueError('行情日期无效')
        numeric = required[1:]
        frame[numeric] = frame[numeric].apply(pd.to_numeric,errors='raise')
        if not np.isfinite(frame[numeric].to_numpy()).all():
            raise ValueError('行情非有限值')
        if ((frame[['open','high','low','close']] <= 0).any().any() or (frame['volume'] < 0).any()
                or (frame['high'] < frame[['open','close','low']].max(axis=1)).any()
                or (frame['low'] > frame[['open','close','high']].min(axis=1)).any()):
            raise ValueError('OHLCV 无效')
        return frame.sort_values('date').reset_index(drop=True)

    def _local(self, code, kind, days, end):
        # raw_daily is a stock-only table. Never use index_daily for a bare symbol.
        if kind != 'stock' or not self.database.exists():
            return pd.DataFrame()
        repository = QuantRepository(self.database, read_only=True)
        try:
            frame = load_raw_stock_bars(repository, code, end, days)
        finally:
            repository.close()
        return self._validated(frame,code,end)

    def _remote(self, code, kind, days, end):
        key = f'{kind}:{code}:{days}:{end}'
        if time.time()-self._failures.get(key,0) < 300:
            raise ValueError('行情暂不可用')
        self.cache_path.mkdir(parents=True,exist_ok=True)
        with sqlite3.connect(self.cache_path/'charts.sqlite',timeout=5) as db:
            db.execute('CREATE TABLE IF NOT EXISTS cache (key TEXT PRIMARY KEY, fetched REAL, payload TEXT)')
            row = db.execute('SELECT fetched,payload FROM cache WHERE key=?',(key,)).fetchone()
        if row and time.time()-row[0] < 3600:
            return self._validated(pd.DataFrame(json.loads(row[1])),code,end)
        try:
            start = end-timedelta(days=days*2+45)
            frame = self.provider_factory().history(code,kind,start,end)
            frame = self._validated(frame,code,end)
            if not frame.empty and (frame['date'].dt.date < start).any():
                raise ValueError('行情超出请求日期')
            frame = frame.tail(days).copy()
            payload = frame.copy()
            if not payload.empty:
                payload['date'] = payload['date'].dt.strftime('%Y-%m-%d')
            with sqlite3.connect(self.cache_path/'charts.sqlite',timeout=5) as db:
                db.execute('INSERT OR REPLACE INTO cache VALUES(?,?,?)',
                           (key,time.time(),json.dumps(payload.to_dict('records'),default=str)))
            return frame
        except Exception:
            self._failures[key] = time.time()
            raise

    def chart(self, pick, days=250):
        code,kind = pick['ts_code'],pick['asset_type']
        if not 120 <= days <= 500 or not re.fullmatch(r'\d{6}\.(SH|SZ)',code) or kind not in ('stock','etf'):
            raise ValueError('行情请求参数无效')
        end = self.today()
        result = dict(status='unavailable',ts_code=code,asset_type=kind,kline=[],chart=None,as_of=None,
                      source=None,adjustment='unadjusted',adjustment_label='未复权原始价格',
                      volume_unit='手',stale=None,warnings=['未复权价格在除权除息日可能跳变；指标仅供走势观察。',
                      '当前走势，非当时截图；不替代推荐发布时的参考价。'])
        frame = pd.DataFrame()
        try:
            frame = self._local(code,kind,days,end)
            if not frame.empty:
                result['source'] = 'quant.duckdb/raw_daily'
        except Exception:
            result['warnings'].append('本地完整 OHLCV 暂不可读。')
        age = (end-frame['date'].iloc[-1].date()).days if not frame.empty else None
        if len(frame) < 120 or age > 7:
            try:
                remote = self._remote(code,kind,days,end)
                # Whole-source replacement only; never splice two price histories.
                if not remote.empty and (frame.empty or remote['date'].iloc[-1] >= frame['date'].iloc[-1]):
                    frame = remote
                    result['source'] = 'Tushare/fund_daily' if kind == 'etf' else 'Tushare/daily'
            except Exception:
                # Provider exceptions can contain secrets; return only our fixed text.
                result['warnings'].append('按需行情不可用或校验失败，未补造缺失数据。')
        if frame.empty:
            result['message'] = '暂无可信的完整 OHLCV 行情，无法绘制 K 线和砖型图。'
            return result
        result['as_of'] = frame['date'].iloc[-1].date().isoformat()
        age = (end-frame['date'].iloc[-1].date()).days
        result['stale'] = age > 7
        result['warnings'].append(f'距今 {age} 个自然日；未核验最新交易日或停牌状态。')
        if result['stale']:
            result['warnings'].append('行情可能陈旧，请以截止日期为准。')
        if len(frame) < 120:
            result.update(status='insufficient',message=f'仅有 {len(frame)} 根完整行情；至少需要 120 根用于指标与砖型图预热。')
            return result
        prepared = prepare_zg_frame(frame)
        bundle = build_zg_bundle(code,prepared)
        kline = prepared[['date','open','high','low','close','volume']].copy()
        kline['date'] = kline['date'].dt.strftime('%Y-%m-%d')
        result.update(status='available',message='',kline=kline.to_dict('records'),chart=bundle['chart'])
        return result
