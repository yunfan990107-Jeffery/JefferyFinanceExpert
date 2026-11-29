"""Content-identified catalog; never move, recompute or delete source caches."""
from collections import Counter, defaultdict
from functools import lru_cache
import hashlib
import json
import os
from pathlib import Path
import uuid

import pyarrow.parquet as pq

ROOTS = ('data/quant/factor_cache', 'data/quant/research_cache')
INDEX = ('ts_code', 'trade_date')
PROTECTED = ('data/quant/research_cache/cash-breadth-reversal/',
             'data/quant/research_cache/strategy-one-forward/')
LABELS = {'net_return_pct','slot_return','complete_return','market_excess',
          'industry_excess','strict_excess','status','entered','period','event_id'}
STATE_FEATURES = {'open','close','continuous_close','ordinal','ma5','ma20',
                  'low_volatility','momentum_change','upper_shadow','up_volume_fraction10',
                  'volume_ratio5','market_breadth60','market_change5'}
QUOTE_FIELDS = {'open','high','low','close','pre_close','volume_shares','amount_yuan',
                'adj_factor','continuous_open','continuous_high','continuous_low',
                'continuous_close','up_limit','down_limit','limit_status','is_suspended',
                'is_st_approx','is_tradable','is_entry_eligible'}


def digest(value):
    text = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',',':'))
    return hashlib.sha256(text.encode('utf-8')).hexdigest()


def sha_file(path):
    with Path(path).open('rb') as handle:
        return hashlib.file_digest(handle, 'sha256').hexdigest()


def source_path(root, relative):
    root = Path(root).resolve()
    normalized = str(relative).replace('\\','/')
    if any(part in ('.','..','') for part in normalized.split('/')):
        raise ValueError('source path must be canonical without parent segments')
    if not any(normalized.startswith(prefix+'/') for prefix in ROOTS):
        raise ValueError('source outside approved cache roots')
    path = root / normalized
    resolved = path.resolve()
    if not resolved.is_relative_to(root):
        raise ValueError('source escapes workspace')
    for part in (path, *path.parents):
        if part == root:
            break
        if part.is_symlink() or (hasattr(part,'is_junction') and part.is_junction()):
            raise ValueError('symlink/junction sources are not supported')
    if not any(resolved.is_relative_to(root/prefix) for prefix in ROOTS):
        raise ValueError('source escapes approved cache roots')
    return resolved


@lru_cache(maxsize=1)
def factor_profiles():
    # Import declarations only: no factor calculation, database or network.
    from core.quant.factors.registry import registered_factors
    return {f"{d.name.replace('.', '_')}_v{d.version}":
            dict(name=d.name, version=d.version, columns=[c.name for c in d.output_columns])
            for d in registered_factors()}


def classify(relative, columns, suffix):
    feature_columns, label_columns = [], []
    profile = None
    if relative.startswith(PROTECTED):
        kind, restriction = 'protected_input', 'Frozen input dependency; inspect only, preserve original path and content.'
    elif suffix != '.parquet':
        kind, restriction = 'metadata', 'Research metadata, not a strategy feature panel.'
    elif relative.startswith('data/quant/factor_cache/'):
        profile = factor_profiles().get(relative.split('/')[3])
        if profile and set(columns) == set(INDEX) | set(profile['columns']):
            kind = 'factor_output'
            feature_columns = profile['columns']
            restriction = 'Input universe and original parameters unverified; restricted existing stock-day observations, not full-market selection or a default-parameter guarantee.'
        else:
            kind, restriction = 'unknown', 'Unregistered factor version/schema; no feature-read authorization.'
    elif relative.startswith('data/quant/research_cache/factor-census/'):
        if set(INDEX).issubset(columns) and LABELS.intersection(columns):
            kind = 'legacy_mixed'
            label_columns = sorted(LABELS.intersection(columns))
            restriction = 'D0 outcome/purge-derived sample; removing labels does not repair membership. Legacy evaluation only; maturity unverified.'
        else:
            kind, restriction = 'research_summary', 'Coverage/summary output, not a stock-day feature or outcome panel.'
    elif relative.startswith('data/quant/research_cache/d42-features/'):
        kind = 'selected_sample_features'
        feature_columns = sorted(STATE_FEATURES.intersection(columns))
        restriction = 'Stock cohort selected from historical filled orders; restricted retrospective observations, not an ex-ante universe.'
    elif relative.startswith('data/quant/research_cache/d54-double5-sector/') and Path(relative).name.startswith('quotes-'):
        kind = 'quote_snapshot'
        feature_columns = sorted(QUOTE_FIELDS.intersection(columns))
        restriction = 'Experiment-selected stock/date quotes; restricted observations, not a certified full-market universe.'
    else:
        kind, restriction = 'research_panel', 'Legacy experiment-specific panel; roles/sampling not audited, inspect only.'
    return dict(kind=kind, restriction=restriction, feature_columns=feature_columns,
                label_columns=label_columns, factor=profile,
                full_universe_certified=False, label_maturity_verified=False,
                original_parameters_verified=False)


def describe_asset(root, relative):
    path = source_path(root,relative)
    before = path.stat()
    row = dict(path=relative,bytes=before.st_size,mtime_ns=before.st_mtime_ns,
               sha256=sha_file(path),rows=None,columns=[],types={},date_min=None,date_max=None,error=None)
    if path.suffix.lower() == '.parquet':
        try:
            panel = pq.ParquetFile(path)
            row['rows'] = panel.metadata.num_rows
            row['columns'] = panel.schema_arrow.names
            row['types'] = {field.name:str(field.type) for field in panel.schema_arrow}
            if 'trade_date' in row['columns'] and 'trade_date' in panel.schema.names:
                column = panel.schema.names.index('trade_date')
                bounds = [panel.metadata.row_group(n).column(column).statistics
                          for n in range(panel.metadata.num_row_groups)]
                if bounds and all(b is not None and b.has_min_max for b in bounds):
                    row['date_min'] = str(min(b.min for b in bounds))
                    row['date_max'] = str(max(b.max for b in bounds))
        except (OSError, ValueError) as exc:
            row['error'] = type(exc).__name__ + ': ' + str(exc)
    row.update(classify(relative,row['columns'],path.suffix.lower()))
    if row['error']:
        row.update(kind='invalid',feature_columns=[],label_columns=[],restriction='Invalid parquet; inspect error and preserve source.')
    after = path.stat()
    if (before.st_size,before.st_mtime_ns) != (after.st_size,after.st_mtime_ns):
        raise ValueError('source drift during indexing: '+relative)
    row['asset_id'] = digest([relative,row['sha256']])[:24]
    return row


def build_catalog(root):
    root = Path(root).resolve()
    assets = []
    for prefix in ROOTS:
        base = root/prefix
        if not base.exists():
            continue
        # Resolve every source; directory links are rejected rather than followed.
        for path in sorted(base.rglob('*')):
            if path.is_symlink() or (hasattr(path,'is_junction') and path.is_junction()):
                raise ValueError('symlink/junction found during indexing')
            if path.is_file():
                assets.append(describe_asset(root,path.relative_to(root).as_posix()))
    # Do not publish a catalog over files that changed while the scan progressed.
    for row in assets:
        now = source_path(root,row['path']).stat()
        if (now.st_size,now.st_mtime_ns) != (row['bytes'],row['mtime_ns']):
            raise ValueError('source drift before catalog publication: '+row['path'])
    groups = defaultdict(list)
    for row in assets:
        groups[row['sha256']].append(row)
    duplicates = [dict(sha256=sha,files=len(rows),bytes_each=rows[0]['bytes'],
                       redundant_bytes=rows[0]['bytes']*(len(rows)-1),asset_ids=[r['asset_id'] for r in rows])
                  for sha,rows in sorted(groups.items()) if len(rows)>1]
    catalog = dict(schema_version='research-assets.v1', roots=list(ROOTS), assets=assets,
                   duplicate_groups=duplicates,
                   summary=dict(files=len(assets),bytes=sum(a['bytes'] for a in assets),
                                kinds=dict(Counter(a['kind'] for a in assets)),
                                duplicate_redundant_bytes=sum(g['redundant_bytes'] for g in duplicates)),
                   warning='Discovery/projection only. No legacy asset is certified as a full point-in-time universe.')
    catalog['catalog_id'] = digest(catalog)
    return catalog


def validate_catalog(catalog):
    if catalog.get('schema_version') != 'research-assets.v1':
        raise ValueError('unsupported catalog schema')
    payload = {k:v for k,v in catalog.items() if k!='catalog_id'}
    if digest(payload) != catalog.get('catalog_id'):
        raise ValueError('catalog identity mismatch')
    ids = [row['asset_id'] for row in catalog['assets']]
    if len(set(ids)) != len(ids):
        raise ValueError('duplicate asset identity')


def _atomic_text(path, value):
    temporary = path.with_name('.'+path.name+'.'+uuid.uuid4().hex+'.tmp')
    try:
        temporary.write_text(value,encoding='utf-8')
        os.replace(temporary,path)
    finally:
        temporary.unlink(missing_ok=True)


def save_catalog(root, catalog):
    validate_catalog(catalog)
    base = Path(root).resolve()/'data/research_assets'
    if base.resolve() != base:
        raise ValueError('catalog output must not be redirected')
    base.mkdir(parents=True,exist_ok=True)
    path = base/f"catalog-{catalog['catalog_id']}.json"
    value = json.dumps(catalog,ensure_ascii=False,indent=2)+'\n'
    try:
        with path.open('x',encoding='utf-8') as handle:
            handle.write(value)
    except FileExistsError:
        if path.read_text(encoding='utf-8') != value:
            raise ValueError('immutable catalog already exists with different content')
    _atomic_text(base/'latest.json',json.dumps({'catalog':path.name,'catalog_id':catalog['catalog_id']})+'\n')
    lines = ['# 研究资产目录','',catalog['warning'],'',
             f"Catalog: `{catalog['catalog_id']}`",'',
             '| 类别 | 文件 | 逻辑字节 |','|---|---:|---:|']
    for kind,count in sorted(catalog['summary']['kinds'].items()):
        lines.append(f"| {kind} | {count} | {sum(r['bytes'] for r in catalog['assets'] if r['kind']==kind)} |")
    lines += ['', '## 资产清单','', '| ID | 类型 | 行数 | 原路径 |', '|---|---|---:|---|']
    lines += [f"| `{r['asset_id']}` | {r['kind']} | {r['rows']} | `{r['path']}` |" for r in catalog['assets']]
    _atomic_text(base/'catalog.md','\n'.join(lines)+'\n')
    return path
