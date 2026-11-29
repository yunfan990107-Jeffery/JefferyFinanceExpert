"""Explicit projections: never silently turn a legacy sample into a universe."""
from datetime import date, datetime, time
import json
from pathlib import Path

import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

from .catalog import INDEX, classify, sha_file, source_path, validate_catalog


class AssetCatalog:
    def __init__(self, root, path=None):
        self.root = Path(root).resolve()
        base = self.root/'data/research_assets'
        if base.resolve() != base:
            raise ValueError('catalog directory must not be redirected')
        if path is None:
            pointer = json.loads((base/'latest.json').read_text(encoding='utf-8'))
            path = base/pointer['catalog']
        path = Path(path).resolve()
        if not path.is_relative_to(base.resolve()):
            raise ValueError('catalog path outside research asset directory')
        self.catalog = json.loads(path.read_text(encoding='utf-8'))
        validate_catalog(self.catalog)
        self._assets = {r['asset_id']:r for r in self.catalog['assets']}

    def list(self, *, kind=None):
        return [dict(row) for row in self.catalog['assets'] if kind is None or row['kind']==kind]

    def inspect(self, asset_id):
        return dict(self._assets[asset_id])

    def _checked(self, asset_id):
        row = self.inspect(asset_id)
        path = source_path(self.root,row['path'])
        if sha_file(path) != row['sha256']:
            raise ValueError('source drift; reindex rather than silently reuse stale metadata')
        profile = classify(row['path'],row['columns'],path.suffix.lower())
        if any(profile[key] != row[key] for key in ('kind','feature_columns','label_columns')):
            raise ValueError('source classification drift')
        return row,path

    def features(self, asset_id, *, columns, start, end, codes, acknowledge_partial=False):
        row,path = self._checked(asset_id)
        if row['kind'] not in ('factor_output','selected_sample_features','quote_snapshot'):
            raise ValueError('asset is not authorized for feature projection: '+row['restriction'])
        if not acknowledge_partial:
            raise ValueError('restricted sample: explicitly acknowledge_partial=True; never use membership as a universe')
        return self._read(row,path,columns,start,end,codes,row['feature_columns'],'existing_stock_days')

    def legacy_labels(self, asset_id, *, columns, start, end, codes, purpose):
        if purpose != 'legacy_evaluation':
            raise ValueError('legacy_evaluation is the only allowed purpose; label maturity is not verified for training')
        row,path = self._checked(asset_id)
        if row['kind'] != 'legacy_mixed':
            raise ValueError('asset is not a registered legacy label panel')
        return self._read(row,path,columns,start,end,codes,row['label_columns'],purpose)

    def _read(self, row, path, columns, start, end, codes, allowed, purpose):
        if not isinstance(columns,(list,tuple)) or not columns or len(set(columns))!=len(columns):
            raise ValueError('explicit nonempty unique columns required')
        if not set(columns).issubset(set(allowed)):
            raise ValueError('column is not authorized for this projection')
        if not isinstance(codes,(list,tuple)) or not codes or not all(isinstance(c,str) and c for c in codes):
            raise ValueError('explicit nonempty stock codes required')
        lo,hi = date.fromisoformat(str(start)),date.fromisoformat(str(end))
        if lo>hi:
            raise ValueError('start must not exceed end')
        schema = pq.ParquetFile(path).schema_arrow
        if not set(INDEX).issubset(schema.names):
            raise ValueError('stock/date index required')
        kind = schema.field('trade_date').type
        if pa.types.is_date(kind):
            lower,upper=lo,hi
        elif pa.types.is_timestamp(kind):
            lower,upper=datetime.combine(lo,time.min),datetime.combine(hi,time.max)
        elif pa.types.is_string(kind) or pa.types.is_large_string(kind):
            lower,upper=str(lo),str(hi)
        else:
            raise ValueError('unsupported trade_date type')
        selected = [*INDEX,*columns]
        before = path.stat()
        frame = pq.read_table(path,columns=selected,
            filters=[('trade_date','>=',lower),('trade_date','<=',upper),('ts_code','in',list(codes))]).to_pandas()
        after = path.stat()
        if (before.st_size,before.st_mtime_ns)!=(after.st_size,after.st_mtime_ns):
            raise ValueError('source drift while reading')
        frame['trade_date']=pd.to_datetime(frame.trade_date).dt.date
        if frame[list(INDEX)].isna().any().any() or frame.duplicated(list(INDEX)).any():
            raise ValueError('missing or duplicate stock-day index')
        frame=frame.sort_values(list(INDEX),kind='stable').reset_index(drop=True)
        frame.attrs.update(asset_id=row['asset_id'],source_sha256=row['sha256'],purpose=purpose,
                           restriction=row['restriction'],full_universe_certified=False,label_maturity_verified=False,
                           original_parameters_verified=False)
        return frame
