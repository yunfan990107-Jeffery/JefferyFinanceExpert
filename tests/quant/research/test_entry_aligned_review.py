import importlib
import hashlib


def test_review_hashes_validate_engine_sources_but_not_its_own_regenerated_reports(tmp_path):
    m=importlib.import_module('core.quant.research.entry_aligned_review')
    data=tmp_path/'equity.csv';data.write_text('original curve',encoding='utf-8')
    report=tmp_path/'independent_review.json';report.write_text('old report',encoding='utf-8')
    manifest={'output_hashes':{p.name:hashlib.sha256(p.read_bytes()).hexdigest() for p in [data,report]}}
    report.write_text('new report',encoding='utf-8')
    assert m.source_hash_checks(tmp_path,manifest)=={'equity.csv':True}
    data.write_text('tampered curve',encoding='utf-8')
    assert m.source_hash_checks(tmp_path,manifest)=={'equity.csv':False}
