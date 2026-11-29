from datetime import date
import json

import pytest

from core.quant.config import QuantSettings


def service(tmp_path):
    from core.strategy_platform.service import PlatformService
    return PlatformService(tmp_path/'platform', QuantSettings(tmp_path/'missing.duckdb',tmp_path/'runs'), launch=False)


def test_submission_persists_definition_and_request_without_market_writes(tmp_path):
    app = service(tmp_path)
    run = app.submit('screen',['strategy-one-d23'],date(2026,9,28),date(2026,9,28))
    assert run['status'] == 'queued'
    request = json.loads((tmp_path/'platform/jobs'/run['run_id']/'request.json').read_text(encoding='utf-8'))
    assert request['definitions'][0]['id'] == 'strategy-one-d23'
    assert request['definitions'][0]['definition_hash']
    assert request['code_hashes']
    assert not (tmp_path/'missing.duckdb').exists()


@pytest.mark.parametrize('kind,ids,start,end,stock',[
    ('screen',['missing'],date(2026,1,1),date(2026,1,1),None),
    ('screen',['strategy-one-d23'],date(2026,1,1),date(2026,1,2),None),
    ('compare',['strategy-one-d23'],date(2026,1,1),date(2026,1,2),'300001.SZ'),
    ('backtest',['strategy-one-d23'],date(2026,1,2),date(2026,1,1),None),
    ('backtest',['strategy-one-d23'],date(2099,1,1),date(2099,1,2),None),
])
def test_submit_rejects_invalid_requests(tmp_path,kind,ids,start,end,stock):
    with pytest.raises((ValueError,KeyError)):
        service(tmp_path).submit(kind,ids,start,end,stock)


def test_worker_records_data_failure_not_empty_success(tmp_path):
    from core.strategy_platform.worker import execute
    app = service(tmp_path)
    run = app.submit('screen',['double-five-template'],date(2026,1,2),date(2026,1,2))
    execute(app.root,run['run_id'])
    state = app.status(run['run_id'])
    assert state['status'] == 'failed'
    assert state['error']
    assert not (app.root/'jobs'/run['run_id']/'result.json').exists()


def test_read_unknown_job_and_path_is_rejected(tmp_path):
    app = service(tmp_path)
    with pytest.raises(KeyError): app.status('../.env')
    with pytest.raises(KeyError): app.status('a'*32)


def test_paper_is_read_only_and_does_not_create_missing_journal(tmp_path):
    app = service(tmp_path)
    missing = tmp_path/'nonexistent-paper'
    result = app.paper_status(missing)
    assert result['status'] == 'not_initialized'
    assert not missing.exists()


def test_process_liveness_check_never_uses_os_kill_on_windows():
    import os
    from core.strategy_platform.service import process_alive
    assert process_alive(os.getpid())
    assert not process_alive(0)


def test_readiness_reports_missing_database_without_creating_it(tmp_path):
    app = service(tmp_path)
    with pytest.raises(Exception):
        app.data_status()
    assert not (tmp_path/'missing.duckdb').exists()


def test_chart_uses_hashed_snapshot_and_normalizes_to_signal_raw_price(tmp_path):
    from tests.strategy_platform.test_plugins import bars
    from core.strategy_platform.data import save_inputs
    from core.strategy_platform.storage import write_json,sha_file
    app=service(tmp_path)
    frame=bars()
    day=frame.trade_date.iloc[-1]
    run=app.submit('screen',['double-five-template'],day,day)
    folder=app.folder(run['run_id'])
    for col in ('open','high','low','close'):
        frame['continuous_'+col]*=10
    hashes=save_inputs(folder/'inputs/0',history=frame)
    row=dict(ts_code='600000.SH',close=float(frame.close.iloc[-1]))
    write_json(folder/'result.json',dict(kind='screen',reports=[dict(signal_date=str(day),candidates=[row],metadata=dict(input_hashes=hashes))]))
    write_json(folder/'state.json',dict(run,status='done',result_hash=sha_file(folder/'result.json')))
    chart=app.chart(run['run_id'],'600000.SH')
    assert chart['kline'][-1]['close']==pytest.approx(row['close'])
    assert chart['kline'][-1]['date']==str(day)
    assert len(chart['zg']['chart']['brick'])==len(frame)


def test_worker_process_lock_is_exclusive_and_released(tmp_path):
    from core.strategy_platform.locking import worker_lock
    with worker_lock(tmp_path):
        with pytest.raises(ValueError,match='已有'):
            with worker_lock(tmp_path):
                pytest.fail('second worker entered')
    with worker_lock(tmp_path):
        pass


def test_interrupted_jobs_are_not_reported_as_running(tmp_path):
    from core.strategy_platform.storage import write_json
    app=service(tmp_path)
    run=app.submit('screen',['double-five-template'],date(2026,1,2),date(2026,1,2))
    write_json(app.folder(run['run_id'])/'state.json',dict(run,owner_pid=0))
    assert app.status(run['run_id'])['phase']=='interrupted'
