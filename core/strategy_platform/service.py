"""Application service: registered IDs, isolated serial jobs, read-only journals."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, time
import os
from pathlib import Path
import re
import subprocess
import sys
import uuid
from zoneinfo import ZoneInfo

from core.quant.config import QuantSettings
from core.quant.data.repository import QuantRepository
from .registry import ROOT, StrategyRegistry
from .storage import read_json, write_json, sha_file

JOB_ID = re.compile(r'^[0-9a-f]{32}$')
STOCK = re.compile(r'^(?:60[0135]\d{3}\.SH|00[0123]\d{3}\.SZ)$')


def process_alive(pid):
    if not isinstance(pid,int) or pid<=0:
        return False
    if os.name=='nt':
        import ctypes
        kernel = ctypes.windll.kernel32
        kernel.OpenProcess.restype = ctypes.c_void_p
        kernel.GetExitCodeProcess.argtypes = [ctypes.c_void_p,ctypes.POINTER(ctypes.c_ulong)]
        kernel.CloseHandle.argtypes = [ctypes.c_void_p]
        handle = kernel.OpenProcess(0x1000,False,pid)
        if not handle:
            return False
        try:
            code = ctypes.c_ulong()
            return bool(kernel.GetExitCodeProcess(handle,ctypes.byref(code))) and code.value==259
        finally:
            kernel.CloseHandle(handle)
    try:
        os.kill(pid,0)
        return True
    except OSError:
        return False


def runtime_hashes():
    paths = [*sorted((ROOT/'core/quant').rglob('*.py')),
             *sorted((ROOT/'core/strategy_platform').glob('*.py')),
             ROOT/'config/quant/defaults.json']
    return {str(p.relative_to(ROOT)).replace('\\','/'):sha_file(p) for p in paths}


class PlatformService:
    def __init__(self, root=None, settings=None, *, launch=True):
        self.root = Path(root or ROOT/'data/strategy_platform').resolve()
        self.settings = settings or QuantSettings.from_env()
        self.registry = StrategyRegistry(self.root)
        self.launch = launch
        self.pool = ThreadPoolExecutor(max_workers=1,thread_name_prefix='strategy-worker') if launch else None

    def folder(self, key):
        if not JOB_ID.fullmatch(key):
            raise KeyError(key)
        folder = self.root/'jobs'/key
        if not (folder/'state.json').is_file():
            raise KeyError(key)
        return folder

    def submit(self, kind, strategy_ids, start, end, stock=None):
        now = datetime.now(ZoneInfo('Asia/Shanghai'))
        if start > end or end > now.date() or (end == now.date() and now.time()<time(15,5)):
            raise ValueError('日期无效，不能使用未来或尚未收盘的数据')
        if kind not in ('screen','backtest','compare'):
            raise ValueError('未知任务类型')
        if not strategy_ids or len(strategy_ids)>8 or len(set(strategy_ids))!=len(strategy_ids):
            raise ValueError('请选择1至8个不重复策略版本')
        if kind != 'compare' and len(strategy_ids)!=1:
            raise ValueError('选股或回测一次选择一个策略')
        if kind=='screen' and start!=end:
            raise ValueError('选股必须指定单个信号日期')
        if (kind=='compare' and not stock) or (stock and not STOCK.fullmatch(stock)):
            raise ValueError('单股比较仅支持沪深主板股票，如600000.SH')
        if kind!='compare' and stock:
            raise ValueError('股票限制仅允许用于单股比较')
        definitions = [self.registry.get(key) for key in strategy_ids]
        if any(kind not in row['capabilities'] for row in definitions):
            raise ValueError('策略未声明该运行能力')
        key = uuid.uuid4().hex
        folder = self.root/'jobs'/key
        write_json(folder/'request.json',dict(run_id=key,kind=kind,start=start,end=end,stock=stock,
            definitions=definitions,db_path=str(self.settings.db_path.resolve()),code_hashes=runtime_hashes()))
        state = dict(run_id=key,status='queued',phase='queued',message='排队等待独立计算进程',
                     kind=kind,strategy_ids=strategy_ids,start=str(start),end=str(end),stock=stock,
                     created_at=now.isoformat(),owner_pid=os.getpid())
        write_json(folder/'state.json',state)
        if self.pool:
            self.pool.submit(self._launch,key)
        return state

    def _launch(self,key):
        folder = self.folder(key)
        try:
            with (folder/'worker.log').open('w',encoding='utf-8') as log:
                result = subprocess.run([sys.executable,'-m','core.strategy_platform.worker',
                    '--root',str(self.root),'--run-id',key],cwd=ROOT,stdout=log,stderr=log,
                    creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0),timeout=7200)
            state = read_json(folder/'state.json')
            if result.returncode or state['status'] not in ('done','failed'):
                raise RuntimeError('计算进程异常终止，请查看本地worker.log；未生成有效结果')
        except Exception as error:
            state = read_json(folder/'state.json')
            write_json(folder/'state.json',dict(state,status='failed',error=str(error),phase='failed'))

    def status(self,key):
        folder = self.folder(key)
        state = read_json(folder/'state.json')
        if state['status'] in ('queued','running') and state.get('owner_pid')!=os.getpid():
            pid = state.get('worker_pid') if state['status']=='running' else state.get('owner_pid')
            if not process_alive(pid):
                state = dict(state,status='failed',phase='interrupted',error='上次服务已中断，请重新提交任务')
                write_json(folder/'state.json',state)
        return state

    def result(self,key):
        state = self.status(key)
        if state['status']!='done':
            raise ValueError('任务尚未成功完成')
        path = self.folder(key)/'result.json'
        if sha_file(path)!=state.get('result_hash'):
            raise ValueError('结果文件校验失败')
        return read_json(path)

    def chart(self,key,code):
        if not STOCK.fullmatch(code):
            raise ValueError('股票代码必须为沪深主板代码')
        result = self.result(key)
        if result['kind']!='screen' or code not in {x['ts_code'] for x in result['reports'][0]['candidates']}:
            raise ValueError('该股票不在本次选股结果中')
        import pandas as pd
        from core.research_zg import build_zg_bundle
        from .storage import clean
        folder = self.folder(key)/'inputs/0'
        identity = read_json(folder/'inputs.json')
        expected=result['reports'][0]['metadata']['input_hashes']
        if identity!=expected:
            raise ValueError('行情快照身份与运行报告不一致')
        path = folder/'history.parquet'
        if sha_file(path)!=identity['history.parquet']:
            raise ValueError('行情快照校验失败')
        frame = pd.read_parquet(path,filters=[('ts_code','==',code)])
        day = result['reports'][0]['signal_date']
        frame = frame.loc[pd.to_datetime(frame.trade_date).dt.date.le(datetime.fromisoformat(day).date())].sort_values('trade_date')
        if len(frame)<60:
            raise ValueError('至少需要60根历史K线')
        normalization=float(frame.close.iloc[-1])/float(frame.continuous_close.iloc[-1])
        chart = pd.DataFrame(dict(date=pd.to_datetime(frame.trade_date),volume=frame.volume_shares,amount=frame.amount_yuan))
        for column in ('open','high','low','close'):
            chart[column] = frame['continuous_'+column].to_numpy()*normalization
        zg = build_zg_bundle(code[:6],chart)
        kline = chart.tail(160).copy()
        kline['date'] = kline.date.dt.strftime('%Y-%m-%d')
        return clean(dict(kline=kline.to_dict('records'),zg=zg,signal_date=day,price_basis='continuous_normalized_to_signal_raw_close'))

    def jobs(self):
        paths = sorted((self.root/'jobs').glob('*/state.json'),key=lambda p:p.stat().st_mtime,reverse=True)[:30]
        return [self.status(path.parent.name) for path in paths]

    def data_status(self):
        repo = QuantRepository(self.settings.db_path,read_only=True)
        try:
            version = repo.data_version()
            if version=='empty':
                return dict(status='empty',latest_date=None)
            day = datetime.strptime(version,'%Y%m%d').date()
            complete = day in repo.completed_partition_dates(day,day) and day in repo.completed_endpoint_dates('valuation_partition',day,day)
            stale=(datetime.now(ZoneInfo('Asia/Shanghai')).date()-day).days>4
            message='行情及估值分区已同步；每个任务仍会检查所需上下文' if complete else '最新数据分区尚不完整'
            if stale:
                message='本地数据不是最新行情；可查看历史结果，研究当前市场前请先更新数据'
            return dict(status='ready' if complete else 'incomplete',latest_date=str(day),
                        data_version=version,stale=stale,message=message)
        finally:
            repo.close()

    def paper_status(self,folder=None):
        from core.quant.research.final_validation import DailyJournal
        folder = Path(folder or ROOT/'data/quant/paper/strategy-one-final-d56-v2')
        if not (folder/'freeze.json').is_file():
            return dict(status='not_initialized',automatic_execution=False)
        journal = DailyJournal(folder)
        proof = journal.verify()
        frozen,records,_ = journal._read()
        accounts = []
        for version in frozen['config']['versions']:
            rows = [x for x in records if x['version']==version and x['prospective']]
            accounts.append(dict(version=version,record_count=len(rows),latest=rows[-1]['payload'] if rows else None))
        return dict(status='frozen',**proof,accounts=accounts,automatic_execution=False,
                    frozen_at=frozen['frozen_at'],message='仅展示已有记录；页面刷新不会执行模拟交易，历史查询不回填订单')
