"""Single isolated process per job. Run only from the project root."""
from __future__ import annotations

import argparse
from datetime import date, datetime
import os
from pathlib import Path

from core.quant.config import QuantSettings
from .plugins import get_plugin, candidate_rows
from .registry import ROOT
from .service import PlatformService
from .storage import read_json, write_json, sha_file, digest
from .locking import worker_lock


def execute(root,key):
    app = PlatformService(root,launch=False)
    folder = app.folder(key)
    state = read_json(folder/'state.json')
    if state['status']!='queued':
        return
    try:
        with worker_lock(app.root):
            _execute(root,key)
    except Exception as error:
        write_json(folder/'state.json',dict(state,status='failed',phase='failed',error=str(error)))


def _execute(root, key):
    app = PlatformService(root,launch=False)
    folder = app.folder(key)
    request = read_json(folder/'request.json')
    state = read_json(folder/'state.json')

    def progress(phase,message):
        nonlocal state
        state = dict(state,status='running',phase=phase,message=message,worker_pid=os.getpid(),updated_at=datetime.now().isoformat())
        write_json(folder/'state.json',state)

    try:
        progress('verifying','检查提交时的策略和代码身份')
        for relative,expected in request['code_hashes'].items():
            if sha_file(ROOT/relative)!=expected:
                raise ValueError(f'任务排队期间代码发生变化：{relative}；请重新提交')
        settings = QuantSettings(Path(request['db_path']),folder)
        start,end = date.fromisoformat(request['start']),date.fromisoformat(request['end'])
        reports = []; prepared_cache = {}
        for definition in request['definitions']:
            # Compare variants share identical candidate inputs; never recompute
            # industry ranks on the single-stock subset.
            cache_key = definition['plugin'] if definition['plugin']=='strategy_one' else definition['definition_hash']
            plugin = get_plugin(definition)
            if cache_key not in prepared_cache:
                inputs = folder/'inputs'/str(len(prepared_cache))
                prepared_cache[cache_key] = plugin.prepare(settings,start,end,inputs,progress,purpose=request['kind'])
            history,actions,ranked,metadata = prepared_cache[cache_key]
            if request['kind']=='screen':
                progress('saving','整理候选与原始排序，保存不可变结果')
                today = ranked.loc[ranked.trade_date.eq(end)].copy()
                quotes = history.loc[history.trade_date.eq(end)]
                if quotes.empty or today.empty:
                    raise ValueError('所选日期无完整行情横截面，不是已证实的零候选')
                ascending = definition['plugin']=='declarative' and definition['spec'].get('ranking',{}).get('direction')=='asc'
                rows = candidate_rows(today,quotes,ascending=ascending)
                from core.quant.data.repository import QuantRepository
                repo = QuantRepository(settings.db_path,read_only=True)
                try:
                    names = repo.connection.execute('SELECT ts_code,name FROM security_master').df()
                    lookup = dict(zip(names.ts_code,names.name))
                finally:
                    repo.close()
                for row in rows:
                    row['name'] = lookup.get(row['ts_code'],row['ts_code'])
                result = dict(kind='screen',strategy=definition,signal_date=str(end),candidates=rows,
                    metadata=metadata,raw_signal_count=int(today.get('raw_hit',today.entry_hit).fillna(False).sum()),
                    warning='收盘后候选，不是账户买入指令；排名分不是上涨概率。次日是否成交仍受仓位、现金与涨跌停约束。')
                reports.append(result)
            else:
                progress('simulating',f"运行真实成交引擎：{definition['name']}")
                report = plugin.backtest_frames(history,actions,start,end,ranked=ranked,stock=request.get('stock'))
                report.update(run_id=key,strategy_definition=definition,input_metadata=metadata)
                report['environment']['data_version'] = metadata['data_version']
                report['scope'] = 'single_stock_entry_restriction_full_market_ranks' if request.get('stock') else 'portfolio'
                reports.append(report)
        result = dict(run_id=key,kind=request['kind'],reports=reports,
                      request_hash=digest(request),code_hashes=request['code_hashes'],prospective=False)
        write_json(folder/'result.json',result)
        write_json(folder/'state.json',dict(state,status='done',phase='done',message='计算完成',
                                          result_hash=sha_file(folder/'result.json')))
    except Exception as error:
        write_json(folder/'state.json',dict(state,status='failed',phase='failed',error=str(error),message='任务失败，未生成有效结果'))


if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('--root',type=Path,required=True)
    parser.add_argument('--run-id',required=True)
    args=parser.parse_args()
    execute(args.root,args.run_id)
