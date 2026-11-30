from datetime import date

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from api.long_term import router
from core import long_term


def client(tmp_path, monkeypatch):
    monkeypatch.setattr(long_term, "DB", tmp_path / "long_term.sqlite")
    monkeypatch.setattr(long_term, "today", lambda: date(2026, 11, 30))
    app = FastAPI()
    app.include_router(router)
    return TestClient(app)


def test_strategy_valuation_is_visible_before_the_first_portfolio_snapshot(tmp_path, monkeypatch):
    api = client(tmp_path, monkeypatch)
    url = "/api/long-term"
    valuation = {"securities": "23456.70", "cash": "5432.10", "available_cash": "4321.09"}
    assert api.put(url + "/strategy-valuations/2026-11-09", json=valuation).status_code == 200
    assert api.put(url + "/strategy-valuations/2026-11-09", json={**valuation, "available_cash": "5500"}).status_code == 422

    state = api.get(url).json()
    assert state["strategy_valuation"] == {
        "date": "2026-11-09", "securities": 23456.70, "cash": 5432.10,
        "available_cash": 4321.09, "value": 28888.80,
    }
    assert state["snapshots"] == state["timeline"] == []
    assert state["summary"]["value"] is None
    assert api.get(url + "/allocation", params={"amount": 1000}).status_code == 409

    assert api.put(url + "/snapshots/2026-11-09", json={"values": {"strategy": 28888.80, "cash": 10000}}).status_code == 200
    assert api.get(url).json()["summary"]["value"] == 38888.80


def test_independent_ledger_and_money_weighted_return(tmp_path, monkeypatch):
    api = client(tmp_path, monkeypatch)
    url = "/api/long-term"
    assert api.get(url).json()["summary"]["value"] is None
    first = api.put(url + "/snapshots/2025-11-30", json={"values": {"nasdaq": 100000}, "reserve": 100000})
    assert first.status_code == 200
    flow = {"date": "2026-05-31", "kind": "salary", "amount": 20000, "period": "2026-05"}
    assert api.put(url + "/flows/pay1", json=flow).status_code == 200
    assert api.put(url + "/flows/pay1", json=flow).status_code == 200
    assert api.put(url + "/snapshots/2026-11-30", json={"values": {"nasdaq": 135000}}).status_code == 200
    state = api.get(url).json()
    assert len(state["flows"]) == 1
    assert state["summary"]["principal"] == 120000
    assert state["summary"]["gain"] == 15000
    assert 0.135 < state["summary"]["xirr"] < 0.138
    assert api.put(url + "/snapshots/2026-12-01", json={"values": {"nasdaq": 0}}).status_code == 422
    assert api.put(url + "/snapshots/2026-11-30", json={"values": {"old": 1}}).status_code == 422


def test_confirmed_assets_keep_their_own_valuation_dates(tmp_path, monkeypatch):
    api = client(tmp_path, monkeypatch)
    url = "/api/long-term"
    assert api.put(url + "/asset-valuations/2026-11-10", json={"cash": 23456.78, "gold": 6543.21}).status_code == 200
    assert api.put(url + "/asset-valuations/2026-11-09", json={"cash": 500}).status_code == 200
    assert api.put(url + "/asset-valuations/2026-11-11", json={"gold": 6600}).status_code == 200
    assert api.put(url + "/asset-valuations/2026-11-11", json={"cash": 100, "strategy": 100}).status_code == 422
    state = api.get(url).json()
    assert state["asset_valuations"] == {
        "cash": {"date": "2026-11-10", "value": 23456.78},
        "gold": {"date": "2026-11-11", "value": 6600},
    }
    assert state["snapshots"] == state["flows"] == []
    assert state["summary"]["value"] is None


def test_due_date_and_allocation(tmp_path, monkeypatch):
    api = client(tmp_path, monkeypatch)
    url = "/api/long-term"
    assert api.put(url + "/settings", json={"salary_amount":18000, "salary_day":31,
        "bonus_amount":0, "bonus_month":2, "bonus_day":31}).status_code == 200
    assert api.put(url + "/snapshots/2026-11-20", json={"values": {"other_cn": 200000, "cash": 300000}}).status_code == 200
    assert api.put(url + "/flows/one", json={"date": "2026-11-30", "kind": "salary", "amount": 5000}).status_code == 200
    state = api.get(url).json()
    assert state["reminders"][0]["due"] == "2026-11-30"
    assert state["reminders"][0]["remaining"] == 13000
    assert state["reminders"][0]["status"] == "due"
    amounts = api.get(url + "/allocation", params={"amount": "15000.03"}).json()["amounts"]
    assert round(sum(amounts.values()), 2) == 15000.03
    assert all(amounts[key] > 0 for key in ("strategy", "icbc", "yangtze"))
    assert amounts["other_cn"] == 0
    assert api.get(url + "/allocation", params={"amount": -1}).status_code == 422


def test_allocation_preview_reuses_snapshot_rules_without_saving(tmp_path, monkeypatch):
    api = client(tmp_path, monkeypatch)
    url = "/api/long-term"
    values = {"strategy": "200000", "cash": "300000"}
    response = api.post(url + "/allocation/preview", json={"values": values, "amount": "15000.03"})
    assert response.status_code == 200
    preview = response.json()
    assert round(sum(preview["amounts"].values()), 2) == 15000.03
    assert preview["amounts"]["strategy"] == 0
    assert preview["amounts"]["icbc"] > 0
    assert api.get(url).json()["snapshots"] == []
    assert api.post(url + "/allocation/preview", json={"values": {"unknown": 10}, "amount": 100}).status_code == 422
    assert api.put(url + "/snapshots/2026-11-20", json={"values": values}).status_code == 200
    assert api.get(url + "/allocation", params={"amount": "15000.03"}).json() == {"date": "2026-11-20", **preview}


def test_unsynced_inflows_and_deletion(tmp_path, monkeypatch):
    api = client(tmp_path, monkeypatch)
    url = "/api/long-term"
    api.put(url + "/snapshots/2026-11-01", json={"values": {"cash": 50000}})
    api.put(url + "/flows/pay2", json={"date": "2026-11-20", "kind": "salary", "amount": 1000})
    assert api.get(url).json()["summary"]["unreflected_flows"] == 1
    assert api.delete(url + "/flows/pay2").status_code == 200
    assert api.get(url).json()["summary"]["unreflected_flows"] == 0
    assert api.delete(url + "/snapshots/2026-11-01").status_code == 200
    assert api.get(url).json()["summary"]["value"] is None


def test_execution_guide_recalculates_each_bonus_release_and_pauses_overweight(tmp_path, monkeypatch):
    api = client(tmp_path, monkeypatch)
    url = "/api/long-term"
    request = {"kind": "bonus", "amount": "600000.01", "arrival": "2026-01-31", "batch": 2,
               "values": {"strategy": 50000, "cash": 50000}, "reserved": {"us_dividend": 10000}}
    response = api.post(url + "/allocation/guide", json=request)
    assert response.status_code == 200
    plan = response.json()
    assert plan["scenario"]
    assert plan["releases"] == [
        {"batch": 1, "date": "2026-01-31", "amount": 200000.01},
        {"batch": 2, "date": "2026-02-28", "amount": 200000},
        {"batch": 3, "date": "2026-03-31", "amount": 200000},
    ]
    assert plan["paused"]["strategy"] == "overweight"
    assert plan["amounts"]["strategy"] == 0
    assert 0 < plan["amounts"]["yangtze"] == plan["amounts"]["icbc"] <= plan['projected_total']*.04
    assert plan['amounts']['hstech']>0
    assert round(sum(plan["amounts"].values()) + plan["unallocated_cash"], 2) == 200000
    assert round(sum(plan["after"].values()), 8) == 100
    assert plan["after"]["strategy"] == 50_000 / 300_000 * 100
    assert plan["schd_deadline"] == "2026-05-28"
    assert api.get(url).json()["snapshots"] == api.get(url).json()["flows"] == []
    assert api.post(url + "/allocation/guide", json={**request, "reserved": {"us_dividend": 50001}}).status_code == 422


def test_execution_guide_can_reallocate_cash_already_in_snapshot(tmp_path, monkeypatch):
    api = client(tmp_path, monkeypatch)
    url = "/api/long-term"
    assert api.put(url + "/snapshots/2026-11-20", json={"values": {"cash": 50000, "nasdaq": 10000}}).status_code == 200
    response = api.post(url + "/allocation/guide", json={"kind": "salary", "amount": 10000,
                        "arrival": "2026-11-30", "from_cash": True})
    assert response.status_code == 200
    plan = response.json()
    assert plan["date"] == "2026-11-20" and not plan["scenario"]
    assert plan["projected_total"] == 60000
    assert plan["releases"] == [{"batch": 1, "date": "2026-11-30", "amount": 10000}]


def test_overweight_domestic_group_does_not_block_underweight_stocks(tmp_path, monkeypatch):
    api = client(tmp_path, monkeypatch)
    values = {"strategy":380000, "other_cn":65000, "nasdaq":23500,
              "sp500":25, "gold":18500, "cash":57000}
    for kind, amount in (("salary", 20000), ("bonus", 300000.01)):
        response = api.post("/api/long-term/allocation/guide", json={"kind":kind, "amount":amount,
                            "arrival":"2026-11-30", "values":values})
        assert response.status_code == 200
        plan = response.json()
        assert plan["paused"]["strategy"] == "overweight"
        assert "domestic_limit" not in plan["paused"].values()
        assert plan["amounts"]["strategy"] == plan["amounts"]["other_cn"] == 0
        assert plan["amounts"]["icbc"] > 0 and plan["amounts"]["yangtze"] > 0
        release = plan["releases"][0]["amount"]
        assert round(sum(plan["amounts"].values()) + plan["unallocated_cash"], 2) == release
        assert round(sum(plan["after"].values()), 8) == 100
        for asset in ("icbc", "yangtze"):
            assert plan["amounts"][asset] <= plan["projected_total"] * .04
    # Already-reserved money counts toward the individual target even before a trade.
    response = api.post("/api/long-term/allocation/guide", json={"kind":"salary", "amount":20000,
                        "arrival":"2026-11-30", "values":values, "reserved":{"icbc":25000}})
    assert response.json()["amounts"]["icbc"] == 0
    assert response.json()["paused"]["icbc"] == "overweight"
    assert api.get("/api/long-term").json()["snapshots"] == []


def test_manager_keeps_stock_conditions_without_a_domestic_group_gate(tmp_path, monkeypatch):
    api = client(tmp_path, monkeypatch)
    url = "/api/long-term"
    values = dict.fromkeys(long_term.ASSETS, 0)
    values.update(strategy=500000, cash=1000000)
    assert api.put(url + "/flows/salary1", json={"date":"2026-11-30", "kind":"salary",
                  "amount":500000, "available_for_planning":True}).status_code == 200
    assert api.put(url + "/snapshots/2026-11-30", json={"values":values}).status_code == 200
    for asset, price in (("yangtze", 25), ("icbc", 6)):
        assert api.put(url + f"/manager/signals/{asset}/2026-11-30", json={
            "price":price, "reference":price+1, "source":"测试核实基线"}).status_code == 200
    manager = api.post(url + "/manager/refresh").json()["manager"]
    for asset in ("yangtze", "icbc"):
        item = next(row for row in manager["pending"] if row["asset"] == asset)
        assert item["next_amount"] == int(round(item["budget"]*100)) * 25 // 100 / 100
        assert item["next_amount"] > 0
        assert "达到基线" in item["status"]
    # Removing the country gate must not remove the stock's price condition.
    api.put(url + "/manager/signals/yangtze/2026-11-30", json={"price":28, "reference":26, "source":"测试核实基线"})
    blocked = next(row for row in api.get(url).json()["manager"]["pending"] if row["asset"] == "yangtze")
    assert blocked["next_amount"] == 0 and "价格未达条件" in blocked["status"]
    # The individual 4% ceiling still prevents executing an older reserved budget.
    values.update(icbc=70000, cash=930000)
    api.put(url + "/snapshots/2026-11-30", json={"values":values})
    blocked = next(row for row in api.get(url).json()["manager"]["pending"] if row["asset"] == "icbc")
    assert blocked["next_amount"] == 0 and "仓位超配" in blocked["status"]


def test_bonus_installments_use_actual_arrival_and_persist(tmp_path, monkeypatch):
    api = client(tmp_path, monkeypatch)
    url = "/api/long-term"
    api.put(url + "/flows/bonus1", json={"date": "2026-01-31", "kind": "bonus", "amount": 300000})
    steps = api.get(url).json()["bonus_batches"]
    assert [step["due"] for step in steps] == ["2026-01-31", "2026-02-28", "2026-03-31"]
    assert api.put(url + "/flows/bonus1/batches/2", json={"complete": True}).status_code == 200
    assert [step["complete"] for step in api.get(url).json()["bonus_batches"]] == [False, True, False]
    assert api.delete(url + "/flows/bonus1").status_code == 200
    assert not api.get(url).json()["bonus_batches"]


def test_manager_reserves_confirmed_funding_once_and_reconciles_a_fill(tmp_path, monkeypatch):
    api = client(tmp_path, monkeypatch)
    url = "/api/long-term"
    values = dict.fromkeys(long_term.ASSETS, 0)
    values.update(strategy=315000, cash=90000)
    assert api.put(url + "/flows/salary1", json={"date":"2026-11-30", "kind":"salary", "amount":20000,
                                                "available_for_planning":True}).status_code == 200
    assert not api.post(url + "/manager/refresh").json()["manager"]["plans"]
    assert api.put(url + "/snapshots/2026-11-30", json={"values":values}).status_code == 200
    state = api.post(url + "/manager/refresh").json()
    manager = state["manager"]
    assert manager["plans"][0]["amount"] == 20000
    assert manager["plans"][0]["paused"]["strategy"] == "overweight"
    assert api.post(url + "/manager/refresh").json()["manager"]["plans"] == manager["plans"]
    nasdaq = next(item for item in manager["pending"] if item["asset"] == "nasdaq")
    fill = {"flow_id":"salary1", "batch":1, "asset":"nasdaq", "date":"2026-11-30", "amount":1000}
    assert api.put(url + "/manager/fills/fill1", json=fill).status_code == 200
    assert api.put(url + "/manager/fills/fill1", json=fill).status_code == 200
    manager = api.post(url + "/manager/refresh").json()["manager"]
    assert manager["bought"] == 1000
    assert next(item for item in manager["pending"] if item["asset"] == "nasdaq")["amount"] == round(nasdaq["amount"] - 1000, 2)
    assert len([item for item in manager["calendar"] if item["type"] == "fill"]) == 1
    plan = manager["plans"][0]
    assert plan["policy_version"] and plan["policy_source"] == "confirmed"
    assert plan["flow_id"] == "salary1"
    settled = next(item for item in plan["assets"] if item["asset"] == "nasdaq")
    assert settled["paid"] == 1000
    assert round(settled["paid"] + settled["reserved"], 2) == settled["budget"]
    assert round(sum(row["budget"] for row in plan["assets"]) + plan["kept"], 2) == plan["amount"]
    assert api.delete(url + "/flows/salary1").status_code == 409


def test_schd_waiting_period_ends_in_review_not_a_buy(tmp_path, monkeypatch):
    from datetime import date

    api = client(tmp_path, monkeypatch)
    url = "/api/long-term"
    monkeypatch.setattr(long_term, "today", lambda: date(2026, 8, 30))
    values = dict.fromkeys(long_term.ASSETS, 0)
    values.update(cash=200000)
    assert api.put(url + "/flows/salary1", json={"date":"2026-08-30", "kind":"salary",
        "amount":20000, "available_for_planning":True}).status_code == 200
    assert api.put(url + "/snapshots/2026-08-30", json={"values":values}).status_code == 200
    assert api.post(url + "/manager/refresh").status_code == 200
    monkeypatch.setattr(long_term, "today", lambda: date(2026, 11, 30))
    assert api.put(url + "/snapshots/2026-11-30", json={"values":values}).status_code == 200
    data = api.get(url).json()
    rows = data["manager"]["pending"]
    item = next(row for row in rows if row["asset"] == "us_dividend")
    assert item["action"] == "review"
    assert item["next_amount"] == 0
    assert item["review_amount"] == item["amount"]


def test_manager_shows_reported_pnl_without_fabricating_portfolio_returns(tmp_path, monkeypatch):
    api = client(tmp_path, monkeypatch)
    url = "/api/long-term"
    assert api.put(url + "/manager/observations/gold/2026-11-10", json={"amount":"-500.23", "label":"银行持仓收益"}).status_code == 200
    state = api.get(url).json()
    assert state["summary"]["xirr"] is None
    assert state["manager"]["observations"] == [{"asset":"gold", "date":"2026-11-10", "amount":-500.23, "label":"银行持仓收益"}]


def test_fund_account_adds_to_existing_positions_without_creating_a_full_snapshot(tmp_path, monkeypatch):
    api = client(tmp_path, monkeypatch)
    url = "/api/long-term"
    api.put(url + "/strategy-valuations/2026-11-09", json={"securities":9000,"cash":1000,"available_cash":750})
    api.put(url + "/asset-valuations/2026-11-10", json={"cash":5000})
    body = {"strategy":3000,"nasdaq":2000,"cash":"0.45"}
    assert api.put(url + "/fund-valuations/2026-11-10", json=body).status_code == 200
    assert api.put(url + "/fund-valuations/2026-11-10", json=body).status_code == 200
    state = api.get(url).json()
    assert state["known_asset_valuations"]["strategy"] == {"date":"2026-11-10","start_date":"2026-11-09","value":13000,"fund_value":3000}
    assert state["known_asset_valuations"]["cash"]["value"] == 5000.45
    assert state["known_asset_valuations"]["nasdaq"]["value"] == 2000
    assert state["strategy_valuation"]["value"] == 10000
    assert state["timeline"] == [] and state["summary"]["xirr"] is None


@pytest.mark.skipif(not long_term.RESEARCH.is_file(), reason="本机缺少私有组合研究归档")
def test_research_exposes_fixed_term_comparisons_from_the_archive(tmp_path, monkeypatch):
    api = client(tmp_path, monkeypatch)
    result = api.get("/api/long-term/research").json()
    assert len(result["samples"]["5"]) == result["cohorts"][0]["count"]
    assert len(result["samples"]["10"]) == result["cohorts"][1]["count"]
    assert {row["name"] for row in result["samples"]["5"][0]["records"]} == {row["name"] for row in result["records"]}
    assert result["records"][0]["path"]["date"]
