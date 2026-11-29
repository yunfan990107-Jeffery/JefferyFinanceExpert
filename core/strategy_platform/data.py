"""Read-only data readiness and reproducible per-run input snapshots."""
from datetime import date
from pathlib import Path

from .storage import sha_file, write_json


def decision_history(history,ranked,day):
    """Chart windows plus today's cross-section, not a copy of ten raw years.

    This is a decision/engine snapshot, not a complete vintage raw database.
    All signal calculations still receive the unchanged full-history frame.
    """
    import pandas as pd
    selected=set(ranked.loc[ranked.trade_date.eq(day)&ranked.entry_hit.fillna(False),'ts_code'])
    chart=history.loc[history.ts_code.isin(selected)].sort_values(['ts_code','trade_date']).groupby('ts_code',sort=False).tail(160)
    return pd.concat([history.loc[history.trade_date.eq(day)],chart],ignore_index=True).drop_duplicates(['ts_code','trade_date']).sort_values(['ts_code','trade_date']).reset_index(drop=True)


def validate_sessions(repo, start, end):
    dates = repo.load_trade_dates(start, end)
    if not dates:
        raise ValueError('所选区间没有已知交易日；请先同步交易日历')
    expected = set(dates)
    daily = repo.completed_partition_dates(start, end)
    valuation = repo.completed_endpoint_dates('valuation_partition', start, end)
    missing = sorted(expected - (daily & valuation))
    if missing:
        raise ValueError(f'行情或估值分区不完整，首个缺失日期 {missing[0]}；请先更新数据')
    return dates


def save_inputs(folder, **frames):
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    hashes = {}
    for name, frame in frames.items():
        path = folder / f'{name}.parquet'
        frame.to_parquet(path, index=False)
        hashes[path.name] = sha_file(path)
    write_json(folder / 'inputs.json', hashes)
    return hashes
