import pytest


def test_watchlist_is_idempotent_and_persists_in_order(tmp_path):
    from core.intelligence_store import IntelligenceStore

    store = IntelligenceStore(tmp_path / "intelligence.sqlite")
    store.add_watch("600519", "贵州茅台")
    store.add_watch("000001", "平安银行")
    store.add_watch("600519", "贵州茅台")

    assert store.list_watchlist() == [
        {"code": "600519", "name": "贵州茅台", "created_at": store.list_watchlist()[0]["created_at"]},
        {"code": "000001", "name": "平安银行", "created_at": store.list_watchlist()[1]["created_at"]},
    ]

    store.remove_watch("600519")
    assert [item["code"] for item in store.list_watchlist()] == ["000001"]


def test_watchlist_rejects_more_than_ten_stocks(tmp_path):
    from core.intelligence_store import IntelligenceStore

    store = IntelligenceStore(tmp_path / "intelligence.sqlite")
    for index in range(10):
        store.add_watch(f"{index:06d}", f"股票{index}")

    with pytest.raises(ValueError, match="最多关注 10 只股票"):
        store.add_watch("600519", "贵州茅台")


def test_report_round_trip_preserves_structured_payload(tmp_path):
    from core.intelligence_store import IntelligenceStore

    store = IntelligenceStore(tmp_path / "intelligence.sqlite")
    payload = {"headline": "流动性中性", "confidence": 68, "sources": ["官方数据"]}
    store.save_report("macro", "global", "hash-1", payload, status="complete")

    report = store.get_latest_report("macro", "global")

    assert report["content_hash"] == "hash-1"
    assert report["payload"] == payload
    assert report["status"] == "complete"


def test_update_run_progress_round_trip(tmp_path):
    from core.intelligence_store import IntelligenceStore

    store = IntelligenceStore(tmp_path / "intelligence.sqlite")
    store.create_update_run("RUN-1")
    store.update_run("RUN-1", status="running", stage="更新宏观数据", progress=35)

    run = store.get_update_run("RUN-1")

    assert run["status"] == "running"
    assert run["stage"] == "更新宏观数据"
    assert run["progress"] == 35
