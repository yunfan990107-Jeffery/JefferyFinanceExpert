from copy import deepcopy
from datetime import date
import json
from pathlib import Path

import pytest

from core import long_term, long_term_hstech


def test_ledger_exposes_current_revision_and_uses_saved_budget_settings(tmp_path, monkeypatch):
    monkeypatch.setattr(long_term, "DB", tmp_path / "ledger.sqlite")

    empty = long_term.state()
    assert empty["policy"]["version"] == "2026-11-24-weekly-execution"
    assert empty["policy"]["configuration_effective_on"] == "2026-11-13"
    assert empty["policy"]["rules_revised_on"] == "2026-11-24"
    assert empty["policy"]["confirmed_on"] == "2026-11-24"
    assert empty["policy"]["bank_confirmed_on"] == "2026-11-14"
    assert empty["settings"]["salary_amount"] == empty["settings"]["bonus_amount"] == 0
    assert sum(asset["target"] for asset in empty["assets"]) == 100

    long_term.write_settings(dict(salary_amount=12345, salary_day=19, bonus_amount=65432, bonus_month=3, bonus_day=7))
    assert long_term.state()["settings"] == dict(
        salary_amount=123.45, salary_day=19, bonus_amount=654.32, bonus_month=3, bonus_day=7,
    )


def test_policy_change_is_visible_in_budget_and_detected_in_strategy_document(tmp_path, monkeypatch):
    from core import long_term_policy as policy

    original = policy.current_policy()
    changed = deepcopy(original)
    changed["version"] = "test-monthly-execution"
    changed["asset_rules"]["gold"]["frequency"] = "monthly"
    del changed["asset_rules"]["gold"]["weekday"]
    path = tmp_path / "policy.json"
    path.write_text(json.dumps(changed), encoding="utf-8")
    monkeypatch.setattr(policy, "current_policy", lambda: policy.load_policy(path))
    monkeypatch.setattr(long_term, "DB", tmp_path / "ledger.sqlite")

    state = long_term.state()
    assert state["policy"]["gold_frequency"] == "monthly"
    assert state["policy"]["gold_weekday"] is None
    assert state["policy"]["asset_rules"]["gold"]["frequency"] == "monthly"
    guide = long_term.contribution_guide({}, {}, 300, kind="bonus", arrival=date(2026, 1, 31), batch=2, from_cash=False)
    assert guide["policy_version"] == changed["version"]
    assert guide["execution_rules"]["gold"]["frequency"] == "monthly"
    assert [part["date"] for part in guide["releases"]] == [date(2026, 1, 31), date(2026, 2, 28), date(2026, 3, 31)]

    document = tmp_path / "strategy.md"
    document.write_text(f"{policy.render_version(original)}\n\n{policy.render_rules_table(original)}\n", encoding="utf-8")
    with pytest.raises(ValueError, match="策略文档"):
        policy.validate_strategy_document(document)
    document.write_text(f"{policy.render_version()}\n\n{policy.render_rules_table()}\n", encoding="utf-8")
    policy.validate_strategy_document(document)
    assert "| 黄金 | 20% | 月投 |" in document.read_text(encoding="utf-8")


def test_policy_rejects_invalid_total_weight(tmp_path):
    from core import long_term_policy as policy

    changed = deepcopy(policy.current_policy())
    changed["asset_rules"]["gold"]["target"] += 1
    path = tmp_path / "invalid.json"
    path.write_text(json.dumps(changed), encoding="utf-8")
    with pytest.raises(ValueError, match="100%"):
        policy.load_policy(path)


def test_local_formal_strategy_document_matches_configuration():
    from core import long_term_policy as policy

    document = Path(__file__).resolve().parents[1] / "投资管理与规划/当前投资策略.md"
    if not document.exists():
        pytest.skip("本地私有策略文档未安装")
    policy.validate_strategy_document(document)


def test_hstech_accepts_the_rule_saved_with_a_plan_and_preserves_legacy_receipt(tmp_path, monkeypatch):
    from core import long_term_policy as policy

    monkeypatch.setattr(long_term, "DB", tmp_path / "ledger.sqlite")
    monkeypatch.setattr(long_term, "today", lambda: date(2026, 11, 30))
    day = date(2026, 11, 27)
    current = policy.asset_rule("hstech")
    signal = {"source_id": current["source_id"], "date": day.isoformat(), "pe": 23}
    assert long_term_hstech.evaluate(signal, long_term.today()) == "hold"
    assert long_term_hstech.evaluate(signal, long_term.today(), {**current, "entry_pe": 23}) == "buy"

    long_term_hstech.sale_receipt("fixture", day, 600)
    with long_term.connection() as db:
        row = db.execute("SELECT flow_id,body FROM manager_plans").fetchone()
        body = json.loads(row["body"])
        assert body["policy_version"] == policy.current_policy()["version"]
        assert body["execution_rules"]["hstech"] == current
        assert body["signal_observation_days"] == {"hstech": None}
        for key in ("policy_version", "policy_source", "execution_rules", "signal_observation_days"):
            del body[key]
        db.execute("UPDATE manager_plans SET body=? WHERE flow_id=?", (json.dumps(body), row["flow_id"]))

    long_term_hstech.sale_receipt("fixture", day, 600)
    with long_term.connection() as db:
        assert db.execute("SELECT COUNT(*) FROM manager_plans").fetchone()[0] == 1
        assert db.execute("SELECT COUNT(*) FROM cashflows").fetchone()[0] == 0
