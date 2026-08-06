from research_report_samples import make_report


def test_store_returns_latest_valid_report(tmp_path):
    from core.research_store import ResearchStore

    report = make_report()
    store = ResearchStore(tmp_path / "research.sqlite")
    store.save_report(report)

    loaded = store.get_current_report(report.code)

    assert loaded is not None
    assert loaded.report_id == report.report_id


def test_store_invalidates_report_with_reason(tmp_path):
    from core.research_store import ResearchStore

    report = make_report()
    store = ResearchStore(tmp_path / "research.sqlite")
    store.save_report(report)
    store.invalidate(report.report_id, "新财报发布")

    loaded = store.get_report(report.report_id)

    assert loaded is not None
    assert loaded.status == "invalidated"
    assert loaded.invalidation_reason == "新财报发布"


def test_lifecycle_detects_structured_price_rule():
    from core.research_store import evaluate_lifecycle

    report = make_report()
    status, reason = evaluate_lifecycle(
        report,
        current_price=93,
        latest_financial_as_of="2026-06-30",
        has_major_event=False,
        zg_reversed=False,
    )

    assert status == "invalidated"
    assert "测试失效条件" in reason


def test_latest_report_uses_version_not_insert_order(tmp_path):
    from core.research_store import ResearchStore

    store = ResearchStore(tmp_path / "research.sqlite")
    first = make_report()
    second = first.model_copy(update={"report_id": "R2"})
    store.save_report(first)
    store.save_report(second)

    assert store.get_current_report(first.code).report_id == "R2"
