from datetime import date
import json
from pathlib import Path
import subprocess
import sys

import pandas as pd
import pytest

from core.quant.factors.registry import resolve
from core.research_assets.catalog import build_catalog, save_catalog, source_path, digest
from core.research_assets.reader import AssetCatalog


def parquet(root, relative, frame):
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    frame.to_parquet(path, index=False)
    return path


def factor_frame():
    definition = resolve('price_volume.double_up_five', '1.0.0')
    data = {'ts_code':['600000.SH','600000.SH','000001.SZ'],
            'trade_date':[date(2026,1,2),date(2026,1,5),date(2026,1,5)]}
    for col in definition.output_columns:
        data[col.name] = [True]*3 if col.dtype == 'bool' else [1,2,3]
    return pd.DataFrame(data)


@pytest.fixture
def assets(tmp_path):
    factor = parquet(tmp_path, 'data/quant/factor_cache/price_volume_double_up_five_v1.0.0/a.parquet', factor_frame())
    # Identical bytes in another input-key path; indexing must not delete either.
    duplicate = factor.with_name('b.parquet')
    duplicate.write_bytes(factor.read_bytes())
    parquet(tmp_path, 'data/quant/research_cache/factor-census/sample/panel-2026.parquet',
            pd.DataFrame({'ts_code':['600000.SH'],'trade_date':[date(2026,1,2)],
                          'return_5':[1.2],'net_return_pct':[8.0],'period':['confirmation'],'status':['closed']}))
    parquet(tmp_path, 'data/quant/research_cache/d42-features/a.parquet',
            pd.DataFrame({'ts_code':['600000.SH'],'trade_date':[date(2026,1,2)],'ma5':[1.0]}))
    parquet(tmp_path, 'data/quant/research_cache/cash-breadth-reversal/a.parquet',factor_frame())
    marker = tmp_path/'data/quant/research_cache/d42-features/a.json'
    marker.write_text('{"identity":{"database_version":"20260929"}}',encoding='utf-8')
    catalog = build_catalog(tmp_path)
    path = save_catalog(tmp_path,catalog)
    return tmp_path, factor, catalog, AssetCatalog(tmp_path,path)


def by_kind(catalog, kind):
    return next(row for row in catalog['assets'] if row['kind'] == kind)


def test_index_classifies_without_copying_and_finds_exact_duplicates(assets):
    root,factor,catalog,reader = assets
    assert len(catalog['assets']) == 6
    assert {row['kind'] for row in catalog['assets']} == {
        'factor_output','legacy_mixed','selected_sample_features','protected_input','metadata'}
    assert len(catalog['duplicate_groups']) == 1
    # The protected-input fixture has identical bytes too; it remains protected.
    assert catalog['duplicate_groups'][0]['files'] == 3
    assert factor.is_file() and factor.with_name('b.parquet').is_file()
    assert not (root/'data/research_assets/features').exists()


def test_factor_projection_requires_acknowledgement_and_filters(assets):
    root,factor,catalog,reader = assets
    asset = by_kind(catalog,'factor_output')
    args = dict(columns=['hit'], start='2026-01-05', end='2026-01-05', codes=['600000.SH'])
    with pytest.raises(ValueError,match='restricted'):
        reader.features(asset['asset_id'],**args)
    result = reader.features(asset['asset_id'],acknowledge_partial=True,**args)
    assert list(result.columns) == ['ts_code','trade_date','hit']
    assert len(result) == 1 and result.ts_code.iloc[0] == '600000.SH'
    assert result.trade_date.iloc[0] == date(2026,1,5)
    assert result.attrs['full_universe_certified'] is False


def test_mixed_panel_cannot_become_features_by_dropping_label_columns(assets):
    _,_,catalog,reader = assets
    asset = by_kind(catalog,'legacy_mixed')
    with pytest.raises(ValueError,match='feature'):
        reader.features(asset['asset_id'],columns=['return_5'],start='2026-01-02',
                        end='2026-01-02',codes=['600000.SH'],acknowledge_partial=True)


def test_legacy_labels_need_explicit_evaluation_and_exclude_features(assets):
    _,_,catalog,reader = assets
    asset = by_kind(catalog,'legacy_mixed')
    args = dict(columns=['net_return_pct'],start='2026-01-02',end='2026-01-02',codes=['600000.SH'])
    with pytest.raises(ValueError,match='legacy_evaluation'):
        reader.legacy_labels(asset['asset_id'],purpose='training',**args)
    result = reader.legacy_labels(asset['asset_id'],purpose='legacy_evaluation',**args)
    assert list(result.columns) == ['ts_code','trade_date','net_return_pct']
    assert result.attrs['label_maturity_verified'] is False
    with pytest.raises(ValueError,match='column'):
        reader.legacy_labels(asset['asset_id'],purpose='legacy_evaluation',**(args|{'columns':['return_5']}))


def test_selected_cohort_is_not_certified_full_universe(assets):
    _,_,catalog,reader = assets
    asset = by_kind(catalog,'selected_sample_features')
    assert 'filled' in asset['restriction']
    with pytest.raises(ValueError,match='restricted'):
        reader.features(asset['asset_id'],columns=['ma5'],start='2026-01-02',end='2026-01-02',codes=['600000.SH'])


def test_protected_inputs_are_inspect_only(assets):
    _,_,catalog,reader = assets
    asset = by_kind(catalog,'protected_input')
    with pytest.raises(ValueError,match='feature'):
        reader.features(asset['asset_id'],columns=['hit'],start='2026-01-02',end='2026-01-02',
                        codes=['600000.SH'],acknowledge_partial=True)


def test_drift_rejected_even_if_file_size_and_schema_match(assets):
    _,factor,catalog,reader = assets
    asset = next(row for row in catalog['assets'] if row['path'].endswith('/a.parquet') and row['kind']=='factor_output')
    frame = factor_frame()
    frame['hit'] = False
    frame.to_parquet(factor,index=False)
    with pytest.raises(ValueError,match='drift'):
        reader.features(asset['asset_id'],columns=['hit'],start='2026-01-02',end='2026-01-05',
                        codes=['600000.SH'],acknowledge_partial=True)


@pytest.mark.parametrize('change',[{'codes':[]},{'columns':[]},{'columns':['net_return_pct']},
                                  {'start':'2026-01-06','end':'2026-01-05'}])
def test_bad_feature_requests_rejected(assets,change):
    _,_,catalog,reader = assets
    args = dict(columns=['hit'],start='2026-01-02',end='2026-01-05',codes=['600000.SH'],acknowledge_partial=True)
    with pytest.raises(ValueError):
        reader.features(by_kind(catalog,'factor_output')['asset_id'],**(args|change))


def test_duplicate_stock_days_rejected(tmp_path):
    frame=factor_frame().iloc[[0,0]].copy()
    parquet(tmp_path,'data/quant/factor_cache/price_volume_double_up_five_v1.0.0/a.parquet',frame)
    catalog=build_catalog(tmp_path)
    reader=AssetCatalog(tmp_path,save_catalog(tmp_path,catalog))
    with pytest.raises(ValueError,match='duplicate'):
        reader.features(catalog['assets'][0]['asset_id'],columns=['hit'],start='2026-01-02',
                        end='2026-01-05',codes=['600000.SH'],acknowledge_partial=True)


def test_broken_parquet_is_visible_but_blocked(tmp_path):
    path=tmp_path/'data/quant/research_cache/unknown/broken.parquet'
    path.parent.mkdir(parents=True)
    path.write_bytes(b'broken')
    catalog=build_catalog(tmp_path)
    assert catalog['assets'][0]['kind']=='invalid'
    assert catalog['assets'][0]['error']


def test_catalog_tampering_rejected(assets):
    root,_,catalog,_=assets
    path=root/'data/research_assets'/f"catalog-{catalog['catalog_id']}.json"
    changed=json.loads(path.read_text(encoding='utf-8'))
    changed['assets'][0]['path']='.env'
    path.write_text(json.dumps(changed),encoding='utf-8')
    with pytest.raises(ValueError,match='identity'):
        AssetCatalog(root,path)


def test_stable_catalog_and_latest_pointer(assets):
    root,_,catalog,_=assets
    assert build_catalog(root)['catalog_id']==catalog['catalog_id']
    assert AssetCatalog(root).catalog['catalog_id']==catalog['catalog_id']


def test_cli_lists_and_inspects_without_importing_strategy_execution(assets):
    root,_,catalog,_=assets
    command=[sys.executable,'-B','-m','core.research_assets','--root',str(root)]
    response=subprocess.run(command+['list','--kind','factor_output'],capture_output=True,text=True)
    assert response.returncode==0,response.stderr
    rows=json.loads(response.stdout)['assets']
    assert len(rows)==2
    response=subprocess.run(command+['inspect',rows[0]['asset_id']],capture_output=True,text=True)
    assert response.returncode==0,response.stderr
    assert json.loads(response.stdout)['sha256']
    response=subprocess.run(command+['inspect','missing'],capture_output=True,text=True)
    assert response.returncode==2


def test_parent_segments_cannot_disguise_a_protected_source(assets):
    root,_,_,_=assets
    with pytest.raises(ValueError,match='path'):
        source_path(root,'data/quant/factor_cache/../research_cache/cash-breadth-reversal/a.parquet')


def test_unregistered_columns_do_not_gain_feature_permissions(tmp_path):
    frame=factor_frame()
    frame['net_return_pct']=99
    parquet(tmp_path,'data/quant/factor_cache/price_volume_double_up_five_v1.0.0/a.parquet',frame)
    catalog=build_catalog(tmp_path)
    assert catalog['assets'][0]['kind']=='unknown'
    assert catalog['assets'][0]['feature_columns']==[]


def test_forging_catalog_roles_does_not_bypass_source_classification(assets):
    root,_,catalog,_=assets
    row=by_kind(catalog,'legacy_mixed')
    row.update(kind='factor_output',feature_columns=['return_5'])
    catalog.pop('catalog_id')
    catalog['catalog_id']=digest(catalog)
    reader=AssetCatalog(root,save_catalog(root,catalog))
    with pytest.raises(ValueError,match='classification drift'):
        reader.features(row['asset_id'],columns=['return_5'],start='2026-01-02',end='2026-01-05',
                        codes=['600000.SH'],acknowledge_partial=True)


def test_immutable_catalog_is_never_overwritten(assets):
    root,_,catalog,_=assets
    path=root/'data/research_assets'/f"catalog-{catalog['catalog_id']}.json"
    path.write_text('changed',encoding='utf-8')
    with pytest.raises(ValueError,match='immutable'):
        save_catalog(root,catalog)
    assert path.read_text(encoding='utf-8')=='changed'


def test_census_coverage_summary_is_not_mislabeled_as_row_level_outcomes(tmp_path):
    parquet(tmp_path,'data/quant/research_cache/factor-census/sample/coverage-2026.parquet',
            pd.DataFrame({'factor_id':['return_5'],'coverage':[0.9]}))
    row=build_catalog(tmp_path)['assets'][0]
    assert row['kind']=='research_summary'
    assert row['feature_columns']==[] and row['label_columns']==[]


def test_new_output_directory_cannot_resolve_to_another_location(tmp_path,monkeypatch):
    catalog=build_catalog(tmp_path)
    target=tmp_path/'data/research_assets'
    original_resolve=Path.resolve
    def redirected(path,*args,**kwargs):
        if path==target:
            return tmp_path/'outside/assets'
        return original_resolve(path,*args,**kwargs)
    monkeypatch.setattr(Path,'resolve',redirected)
    with pytest.raises(ValueError,match='redirected'):
        save_catalog(tmp_path,catalog)
    assert not target.exists()
