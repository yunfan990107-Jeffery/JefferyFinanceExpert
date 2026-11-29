"""Resume only report aggregation from an audited, complete label manifest."""
import argparse
from datetime import date
import hashlib
import json
from pathlib import Path

import pandas as pd

from core.quant.data.repository import QuantRepository
from core.quant.research.attribution_study import aggregate, summarize, label_code_signature


def resume(path: Path):
    manifest = json.loads(path.read_text(encoding='utf-8'))
    if manifest.get('status') not in ('labels_complete', 'complete'):
        raise ValueError('only complete label caches may resume')
    if manifest.get('label_code_signature') != label_code_signature():
        raise ValueError('label dependencies changed; regenerate labels')
    paths = sorted(Path(manifest['cache']).glob('batch-*.parquet'))
    if len(paths) != manifest['cache_batches']:
        raise ValueError('cache batch count mismatch')
    args = argparse.Namespace(**manifest['arguments'])
    repo = QuantRepository(args.db, read_only=True)
    try:
        start, end = date.fromisoformat(args.start), date.fromisoformat(args.end)
        calendar = pd.DatetimeIndex(repo.load_trade_dates(start, end))
        market = repo.load_market_states(start, end, 'market.v1')
        if sorted(market.data_signature.unique()) != manifest['market_data_signatures']:
            raise ValueError('market data signature changed')
        market['trade_date'] = pd.to_datetime(market.trade_date)
        market = market.set_index('trade_date')
        if market.index.has_duplicates:
            raise ValueError('duplicate market dates')
        market['strong'] = market.market_daily_return_ew.ge(manifest['market_strong_threshold'])
    finally:
        repo.close()
    daily, matched = aggregate([str(p) for p in paths], args, market, path.parent)
    summarize(daily, matched, calendar, args, path.parent)
    fingerprint = hashlib.sha256()
    for name in ('attribution_study.py', 'attribution_resume.py', 'calendar_statistics.py'):
        fingerprint.update(Path(__file__).with_name(name).read_bytes())
    manifest.update(status='complete', daily_rows=len(daily), report_code_signature=fingerprint.hexdigest())
    path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps({'stage': 'complete', 'output': str(path.parent.resolve())}, ensure_ascii=False), flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('manifest', type=Path)
    resume(parser.parse_args().manifest)
