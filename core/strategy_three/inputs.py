"""Fresh, identity-bound label-free B1 features from the read-only raw repository."""
from __future__ import annotations

import argparse
from datetime import date
import json
from pathlib import Path
import time

import pandas as pd

from core.quant.data.repository import QuantRepository
from core.strategy_two.data import historical_codes
from core.strategy_two.double5_complement import verify_dependency_hashes
from core.strategy_two.inputs import ROOT, sha256_file, _write_json
from core.strategy_three.signals import build_features, SIGNALS

PROTOCOL = ROOT/'research/backtests/2026-10-25-strategy-three-b1/PROTOCOL.md'
REFERENCE = ROOT/'data/strategy_two/2026-10-22-brick-v1/manifest.json'


def build(database, output, *, limit_codes=None):
    database, output = Path(database).resolve(), Path(output).resolve()
    if output.exists():
        raise FileExistsError('fresh output required: '+str(output))
    reference = json.loads(REFERENCE.read_text(encoding='utf-8'))
    source_sha = sha256_file(database)
    if source_sha != reference['source_sha256']:
        raise ValueError('raw database differs from audited source; re-audit before research')
    wal = Path(str(database)+'.wal')
    if wal.exists() and wal.stat().st_size:
        raise ValueError('active WAL requires a quiescent source')
    dependencies = verify_dependency_hashes(reference['code_hashes'])
    own = {str(p.relative_to(ROOT)).replace('\\','/'):sha256_file(p)
           for p in Path(__file__).parent.glob('*.py')}
    protocol_hash = sha256_file(PROTOCOL)
    started = time.monotonic()
    repo = QuantRepository(database,read_only=True)
    try:
        lo, hi = repo.connection.execute('SELECT min(trade_date),max(trade_date) FROM raw_daily').fetchone()
        full_calendar = repo.load_trade_dates(lo,hi)
        calendar = [d for d in full_calendar if d >= date(2016,1,4)]
        if len(calendar)<22:
            raise ValueError('incomplete event calendar')
        master = repo.connection.execute('SELECT * FROM security_master').df()
        codes = historical_codes(master)
        if limit_codes is not None:
            if limit_codes<1:
                raise ValueError('positive diagnostic code limit required')
            codes = codes[:limit_codes]
        output.mkdir(parents=True)
        (output/'features').mkdir()
        master.to_parquet(output/'master.parquet',index=False)
        repo.load_corporate_actions(calendar[0],calendar[-1]).to_parquet(output/'actions.parquet',index=False)
        manifest = dict(status='running',source=str(database),source_sha256=source_sha,
            reference_manifest_sha256=sha256_file(REFERENCE),protocol_sha256=protocol_hash,
            dependencies=dependencies,code_hashes=own,history_start=str(lo),start=str(calendar[0]),end=str(hi),
            calendar=list(map(str,calendar)),evaluation_signal_end=str(calendar[-22]),
            diagnostic_subset=limit_codes is not None,codes=codes,parts=[],processed_codes=0,
            signals={s:0 for s in SIGNALS},rows=0,eligible_rows=0,
            snapshot_hashes={n:sha256_file(output/n) for n in ('master.parquet','actions.parquet')})
        _write_json(output/'manifest.json',manifest)
        for number,offset in enumerate(range(0,len(codes),64)):
            selected = codes[offset:offset+64]
            raw = repo.load_standard_bars(lo,hi,selected)
            pieces = []
            for code,stock in raw.groupby('ts_code',sort=True):
                stock = stock.sort_values('trade_date').reset_index(drop=True)
                features = build_features(stock,full_calendar)
                pieces.append(features.loc[pd.to_datetime(features.trade_date).dt.date>=calendar[0]])
            if pieces:
                table = pd.concat(pieces,ignore_index=True)
                path = output/f'features/part-{number:04d}.parquet'
                table.to_parquet(path,index=False)
                manifest['parts'].append(dict(path=path.relative_to(output).as_posix(),
                    rows=len(table),sha256=sha256_file(path)))
                manifest['rows'] += len(table)
                manifest['eligible_rows'] += int(table.research_eligible.sum())
                for signal in SIGNALS:
                    manifest['signals'][signal] += int(table[signal].sum())
            manifest.update(processed_codes=min(offset+64,len(codes)),elapsed_seconds=round(time.monotonic()-started,3))
            _write_json(output/'manifest.json',manifest)
            print(json.dumps(dict(phase='b1_features',codes=manifest['processed_codes'],
                rows=manifest['rows'],signals=manifest['signals'],seconds=manifest['elapsed_seconds'])),flush=True)
        if sha256_file(database)!=source_sha or (wal.exists() and wal.stat().st_size):
            raise ValueError('source changed during feature build')
        if sha256_file(PROTOCOL)!=protocol_hash:
            raise ValueError('protocol drift')
        for name,digest in own.items():
            if sha256_file(ROOT/name)!=digest:
                raise ValueError('implementation changed during feature build')
        manifest.update(status='complete',elapsed_seconds=round(time.monotonic()-started,3))
        _write_json(output/'manifest.json',manifest)
        return manifest
    except Exception as error:
        if output.exists() and 'manifest' in locals():
            manifest.update(status='failed',error=f'{type(error).__name__}: {error}')
            _write_json(output/'manifest.json',manifest)
        raise
    finally:
        repo.close()


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--database',type=Path,default=ROOT/'data/quant/quant.duckdb')
    parser.add_argument('--output',type=Path,required=True)
    parser.add_argument('--limit-codes',type=int)
    args=parser.parse_args()
    result=build(args.database,args.output,limit_codes=args.limit_codes)
    print(json.dumps(dict(status=result['status'],signals=result['signals'],seconds=result['elapsed_seconds'])),flush=True)
