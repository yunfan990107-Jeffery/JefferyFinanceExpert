from datetime import date, timedelta
import importlib
import json

import pandas as pd
import pytest

from core.quant.data.repository import QuantRepository
from tests.quant.factors.conftest import random_walk_bars


def module():
    try:
        return importlib.import_module("core.strategy_two.inputs")
    except ModuleNotFoundError:
        pytest.fail("strategy-two audited input bundle is not implemented")


@pytest.fixture
def source(tmp_path):
    database = tmp_path / "source.duckdb"
    repo = QuantRepository(database)
    repo.initialize()
    bars = random_walk_bars(2, 140)
    repo.upsert_frame("security_master", pd.DataFrame([dict(
        ts_code="600000.SH", market="主板", exchange="SSE", list_status="D",
        list_date=date(2000, 1, 1), delist_date=date(2025, 1, 1), is_current_st=True,
    )]))
    raw = bars[["ts_code", "trade_date", "open", "high", "low", "close", "pre_close"]].copy()
    raw["vol"] = bars.volume_shares / 100
    raw["amount"] = bars.amount_yuan / 1000
    repo.upsert_frame("raw_daily", raw)
    repo.upsert_frame("raw_adj_factor", bars[["ts_code", "trade_date", "adj_factor"]])
    repo.upsert_frame("raw_stk_limit", bars[["ts_code", "trade_date", "up_limit", "down_limit"]].iloc[:-1])
    repo.upsert_frame("raw_namechange", pd.DataFrame([dict(
        ts_code="600000.SH", name="ST测试", start_date=bars.trade_date.iloc[120],
        end_date=bars.trade_date.iloc[125], ann_date=bars.trade_date.iloc[119],
    )]))
    repo.close()
    return database, bars


def test_source_audit_counts_missing_limits_without_dropping_delisted(source):
    database, bars = source
    repo = QuantRepository(database, read_only=True)
    try:
        result = module().audit_source(repo, bars.trade_date.iloc[0], bars.trade_date.iloc[-1])
    finally:
        repo.close()
    assert result["daily"]["rows"] == 140
    assert result["daily"]["missing_limits"] == 1
    assert result["daily"]["missing_adjustment"] == 0
    assert result["master"]["delisted_codes"] == 1


def test_bundle_binds_source_hash_and_exports_label_free_history(source, tmp_path):
    database, bars = source
    before = module().sha256_file(database)
    output = tmp_path / "new-inputs"
    manifest = module().build_input_bundle(database, output, start=bars.trade_date.iloc[113])
    assert manifest["status"] == "complete"
    assert manifest["source_sha256"] == before == module().sha256_file(database)
    assert manifest["features"]["rows"] == 27
    part = pd.read_parquet(output / manifest["parts"][0]["path"])
    assert len(part) == 27
    assert part.observed_history.min() == 114
    assert not part.loc[part.trade_date.between(bars.trade_date.iloc[120], bars.trade_date.iloc[125]), "research_eligible"].any()
    assert not part.research_eligible.iloc[-1]  # Last row has no limit record.
    assert not any("future" in name or "profit" in name for name in part.columns)
    stored = json.loads((output / "manifest.json").read_text(encoding="utf-8"))
    assert stored["parts"] == manifest["parts"]
    with pytest.raises(FileExistsError):
        module().build_input_bundle(database, output, start=bars.trade_date.iloc[113])


def test_bundle_rejects_output_inside_source_or_existing_directory(source, tmp_path):
    database, bars = source
    with pytest.raises(FileExistsError):
        module().build_input_bundle(database, tmp_path, start=bars.trade_date.iloc[113])


def test_bundle_rejects_zero_chunk_size_before_creating_output(source, tmp_path):
    database, bars = source
    output = tmp_path / "bad"
    with pytest.raises(ValueError, match="chunk_size"):
        module().build_input_bundle(database, output, chunk_size=0)
    assert not output.exists()


def test_adjustment_jump_audit_only_counts_days_with_actual_quotes(source):
    database, bars = source
    repo = QuantRepository(database)
    # An orphan weekend factor must not look like two economic price jumps.
    weekend = bars.trade_date.iloc[3] + timedelta(days=1)
    repo.upsert_frame("raw_adj_factor", pd.DataFrame([
        dict(ts_code="600000.SH", trade_date=weekend, adj_factor=100.0)
    ]))
    try:
        result = module().audit_source(repo, bars.trade_date.iloc[0], bars.trade_date.iloc[-1])
    finally:
        repo.close()
    assert result["adjustment_jumps"]["rows"] == 0
