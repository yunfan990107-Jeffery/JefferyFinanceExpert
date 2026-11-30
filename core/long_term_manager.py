"""Track confirmed funding, pending investment budgets and observed executions."""
from collections import defaultdict
from datetime import date, timedelta
import json

from core import long_term as ledger
from core import long_term_hstech as hstech
from core import long_term_policy as policy


STOCKS = {"yangtze", "icbc"}
MARKET_ASSETS = ledger.ASSETS.keys() - {"cash", "other_cn"}
SNAPSHOT_MAX_AGE = 7
SCHD_REVIEW = "等待期已满，请复核均线和下一交易日"


def gold_schedule(release_day, budget, weekday=None):
    """Split cents over the configured weekday; holidays require review."""
    if weekday is None:
        weekday = policy.asset_rule("gold")["weekday"]
    start = release_day
    stop = date(start.year + (start.month == 12), start.month % 12 + 1, 1)
    first = start + timedelta(days=(weekday-start.weekday()) % 7)
    if first >= stop:
        start = stop
        stop = date(start.year + (start.month == 12), start.month % 12 + 1, 1)
        first = start + timedelta(days=(weekday-start.weekday()) % 7)
    days=[]
    while first < stop:
        days.append(first.isoformat());first+=timedelta(days=7)
    part,extra=divmod(budget,len(days))
    return [dict(date=day,amount=part+(i<extra)) for i,day in enumerate(days)]


def weekly_due(row, now, last_fill=None, conditional=False):
    rule = row.get("rule") or policy.asset_rule("hstech" if conditional else "gold")
    schedule=gold_schedule(date.fromisoformat(row['date']),row['budget'],rule["weekday"])
    due=sum(item['amount'] for item in schedule if item['date']<=now.isoformat())
    amount=min(row['amount'],max(0,due-row['paid']))
    if conditional:
        # A low valuation must not release many missed weeks in one order.
        if last_fill and (now-date.fromisoformat(last_fill)).days<rule["min_interval_days"]:
            return '本周已投，等待下一周',0
        amount=min(amount,max(item['amount'] for item in schedule))
    if amount:
        return '周投额度已到期，核对交易日后买入',amount
    next_day=next((item['date'] for item in schedule if item['date']>now.isoformat()),None)
    return (f'周投尚未到期，下次 {next_day}' if next_day else '本期周投已完成'),0


def stored_plans(db):
    return [{**dict(row), **json.loads(row["body"])} for row in db.execute(
        "SELECT flow_id,batch,day,valuation_day,created_day,body FROM manager_plans ORDER BY day,flow_id,batch"
    )]


def execution_rule(asset, plan):
    return (plan.get("execution_rules") or {}).get(asset) or policy.asset_rule(asset)


def outstanding(plans, fills):
    filled = defaultdict(int)
    for item in fills:
        filled[item["flow_id"], item["batch"], item["asset"]] += item["amount"]
    rows = []
    for plan in plans:
        for asset, budget in plan["allocations"].items():
            paid = filled[plan["flow_id"], plan["batch"], asset]
            if paid < budget:
                rows.append(dict(flow_id=plan["flow_id"], batch=plan["batch"], date=plan["day"], asset=asset,
                                 budget=budget, paid=paid, amount=budget-paid,
                                 rule=execution_rule(asset, plan)))
    return rows


def funded_releases(db):
    rows = []
    for flow in db.execute("SELECT f.* FROM cashflows f JOIN manager_funding p ON p.flow_id=f.id"):
        arrival = date.fromisoformat(flow["day"])
        for release in ledger.contribution_releases(flow["kind"], flow["amount"], arrival):
            if release["amount"]:
                rows.append({**release, "flow_id":flow["id"], "kind":flow["kind"], "arrival":arrival,
                             "funded":flow["amount"]})
    return sorted(rows, key=lambda row: (row["date"], row["flow_id"], row["batch"]))


def snapshot_usable(snapshot_day, values, now, fills):
    return (values.keys() >= ledger.ASSETS.keys() and (now - date.fromisoformat(snapshot_day)).days <= SNAPSHOT_MAX_AGE
            and all(fill["day"] <= snapshot_day for fill in fills))


def latest_observed_day(db):
    return db.execute("""SELECT MAX(day) FROM (SELECT day FROM asset_valuations UNION ALL
                      SELECT day FROM strategy_valuations UNION ALL SELECT day FROM fund_account_valuations)""").fetchone()[0]


def sync():
    now = ledger.today()
    with ledger.connection() as db:
        db.execute("BEGIN IMMEDIATE")
        snapshot = db.execute("SELECT day,asset_values FROM snapshots ORDER BY day DESC LIMIT 1").fetchone()
        if snapshot is None:
            return
        values = json.loads(snapshot["asset_values"])
        fills = list(db.execute("SELECT * FROM manager_fills"))
        if not snapshot_usable(snapshot["day"], values, now, fills) or (latest_observed_day(db) or "") > snapshot["day"]:
            return
        plans = stored_plans(db)
        reserved = defaultdict(int)
        for row in outstanding(plans, fills):
            reserved[row["asset"]] += row["amount"]
        existing = {(plan["flow_id"], plan["batch"]) for plan in plans}
        latest_signals = dict(db.execute("SELECT asset, MAX(day) FROM manager_signals WHERE day <= ? GROUP BY asset",
                                         (now.isoformat(),)).fetchall())
        for item in funded_releases(db):
            key = item["flow_id"], item["batch"]
            day = item["date"].isoformat()
            if key in existing or item["date"] > now or day > snapshot["day"]:
                continue
            if values["cash"] < sum(reserved.values()) + item["amount"]:
                continue
            guide = ledger.contribution_guide(values, reserved, item["funded"], kind=item["kind"],
                                             arrival=item["arrival"], batch=item["batch"], from_cash=True)
            allocations = {asset: round(amount*100) for asset, amount in guide["amounts"].items()
                           if asset in MARKET_ASSETS and amount > 0}
            kept = item["amount"] - sum(allocations.values())
            body = dict(kind=item["kind"], amount=item["amount"], allocations=allocations, kept=kept, paused=guide["paused"],
                        **policy.plan_rules(allocations),
                        signal_observation_days={asset: latest_signals.get(asset) for asset in allocations})
            db.execute("INSERT INTO manager_plans VALUES (?, ?, ?, ?, ?, ?)",
                       (*key, day, snapshot["day"], now.isoformat(), json.dumps(body)))
            for asset, amount in allocations.items():
                reserved[asset] += amount


def write_fill(key, flow_id, batch, asset, day, amount):
    with ledger.connection() as db:
        db.execute("BEGIN IMMEDIATE")
        if flow_id is not None:
            plan = db.execute("SELECT day,body FROM manager_plans WHERE flow_id=? AND batch=?", (flow_id,batch)).fetchone()
            if plan is None or asset not in json.loads(plan["body"])["allocations"] or day.isoformat() < plan["day"]:
                raise ValueError("成交日期或资产与关联的执行清单不符。")
        db.execute("""INSERT INTO manager_fills VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT(id) DO UPDATE SET
            flow_id=excluded.flow_id,batch=excluded.batch,asset=excluded.asset,day=excluded.day,amount=excluded.amount""",
                   (key,flow_id,batch,asset,day.isoformat(),amount))


def write_observation(asset, day, amount, label):
    with ledger.connection() as db:
        db.execute("INSERT OR REPLACE INTO manager_observations VALUES (?, ?, ?, ?)", (asset,day.isoformat(),amount,label))


def write_signal(asset, day, signal):
    with ledger.connection() as db:
        db.execute("INSERT OR REPLACE INTO manager_signals VALUES (?, ?, ?)", (asset,day.isoformat(),json.dumps(signal)))


def classify(row, signals, last_fills, active_stocks, now, usable, values):
    asset = row["asset"]
    rule = row.get("rule") or policy.asset_rule(asset)
    if not usable:
        return "更新估值后复核", 0
    if asset == "hstech":
        condition=hstech.evaluate(signals.get(asset),now,rule)
        if condition=='verify':
            return "等待同口径最新估值", 0
        if condition=='sell':
            return "估值已回归，停止买入并清仓", 0
        if condition=='hold':
            return "估值未达买入线，继续预留", 0
        if rule["frequency"] == "monthly":
            return "已达到估值条件，按本批月投预算执行", row["amount"]
        status,amount=weekly_due(row,now,last_fills.get(asset),conditional=True)
        return ('符合估值条件，'+status),amount
    if values[asset]*100 > sum(values.values())*ledger.ASSETS[asset][1]:
        return "仓位超配，暂停买入", 0
    if asset == "strategy":
        return "等 D23 信号", 0
    if asset == 'gold' and rule["frequency"] == "weekly":
        schedule=gold_schedule(date.fromisoformat(row['date']),row['budget'],rule["weekday"])
        due=sum(item['amount'] for item in schedule if item['date']<=now.isoformat())
        allowed=min(row['amount'],max(0,due-row['paid']))
        if allowed:
            return '黄金周投到期，核对交易日后买入',allowed
        future=next((item['date'] for item in schedule if item['date']>now.isoformat()),None)
        return (f'黄金周投，下次 {future}，休市顺延' if future else '本期周投已完成'),0
    review_due = asset == "us_dividend" and ledger.month_shift(date.fromisoformat(row["date"]), rule["max_wait_months"]) <= now
    if asset not in STOCKS | {"us_dividend"}:
        return "核对交易日后按计划买入", row["amount"]
    if asset in STOCKS:
        if asset in active_stocks:
            return "前一批计划仍有待买资金", 0
        active_stocks.add(asset)
    signal = signals.get(asset)
    if signal is None or (now-date.fromisoformat(signal["date"])).days > rule["signal_max_age_days"]:
        return (SCHD_REVIEW if review_due else "等待已核实行情"), 0
    if signal["price"] > signal["reference"]:
        return (SCHD_REVIEW if review_due else "价格未达条件，继续等"), 0
    if asset == "us_dividend":
        return "均线条件已满足", row["amount"]
    first_percent, second_percent, _ = rule["tranche_percentages"]
    first = row["budget"]*first_percent//100
    second = first + row["budget"]*second_percent//100
    boundary = next(target for target in (first,second,row["budget"]) if target > row["paid"])
    last_fill = last_fills.get(asset)
    if last_fill and boundary != first and row["paid"] in (first,second) and not (
        signal.get("since_trade_date") == last_fill and (signal.get("sessions_since_trade") or 0) >= rule["min_trade_sessions"]
    ):
        return f"等待满 {rule['min_trade_sessions']} 个该标的交易日", 0
    amount = boundary-row["paid"]
    if amount < round(signal["price"]*100)*rule["lot_size"]:
        return "当前批次预算不足一手，继续预留", 0
    return "达到基线，核对整手和费用", amount


def scenario(state):
    snapshot = state["snapshots"][-1] if state["snapshots"] else None
    next_due = next((item for item in state["reminders"] if item["status"] != "complete"), None)
    if not next_due:
        return None
    values = {asset: item["value"] for asset, item in state["known_asset_valuations"].items()}
    if snapshot:
        values = snapshot["values"]
    if not values:
        return None
    guide = ledger.contribution_guide({key:round(value*100) for key,value in values.items()}, {},
                                       round(next_due["remaining"]*100), kind=next_due["kind"],
                                       arrival=date.fromisoformat(next_due["due"]), batch=1, from_cash=False)
    release=guide['releases'][0]
    weekly={asset:[{**item,'amount':item['amount']/100} for item in gold_schedule(
        release['date'],round(guide['amounts'].get(asset,0)*100),rule["weekday"])]
        for asset, rule in state["policy"]["asset_rules"].items() if rule["frequency"] == "weekly"}
    return {**guide, "kind":next_due["kind"], "total":next_due["remaining"],
            'gold_schedule':weekly.get("gold", []),
            'weekly_schedules':weekly}


def plan_trace(plans, fills):
    filled = defaultdict(int)
    for fill in fills:
        filled[fill["flow_id"], fill["batch"], fill["asset"]] += fill["amount"]
    rows = []
    for plan in plans:
        assets = []
        for asset, budget in plan["allocations"].items():
            paid = filled[plan["flow_id"], plan["batch"], asset]
            assets.append(dict(asset=asset, budget=budget/100, paid=paid/100,
                               reserved=max(0,budget-paid)/100, overrun=max(0,paid-budget)/100))
        metadata = {key: value for key, value in plan.items() if key not in {"body","allocations"}}
        rows.append(ledger.yuan(dict(metadata, assets=assets, policy_version=plan.get("policy_version"),
                                     policy_source=plan.get("policy_source", "unknown")), ("amount","kept")))
    return rows


def view(state):
    now = date.fromisoformat(state["today"])
    with ledger.connection() as db:
        db.execute("BEGIN")
        plans = stored_plans(db)
        fills = [dict(row) for row in db.execute("SELECT * FROM manager_fills ORDER BY day,id")]
        releases = funded_releases(db)
        observations = [ledger.yuan(dict(row), ("amount",)) for row in db.execute(
            "SELECT asset,day AS date,amount,label FROM manager_observations ORDER BY day DESC,asset")]
        signals = {row["asset"]: {"date":row["day"], **json.loads(row["body"])} for row in db.execute(
            "SELECT * FROM manager_signals ORDER BY day")}
        observed_day = latest_observed_day(db)
    snapshot = state["snapshots"][-1] if state["snapshots"] else None
    values = {key:round(value*100) for key,value in snapshot["values"].items()} if snapshot else {}
    pending = outstanding(plans, fills)
    usable = bool(snapshot and snapshot_usable(snapshot["date"], values, now, fills)
                  and (observed_day or "") <= snapshot["date"]
                  and sum(row["amount"] for row in pending) <= values["cash"])
    if snapshot and any(plan['kind']=='hstech_sale' and plan['day']>snapshot['date'] for plan in plans):
        usable=False
    tactical=hstech.view(state,pending,signals)
    active_stocks = set()
    last_fills = {fill["asset"]:fill["day"] for fill in fills}
    total = sum(values.values())
    room = {key:max(0,total*asset[1]//100-values.get(key,0)) for key,asset in ledger.ASSETS.items()}
    for row in pending:
        asset = row["asset"]
        status, desired = classify(row, signals, last_fills, active_stocks, now, usable, values)
        signal = signals.get(asset)
        allowed = desired if asset=='hstech' else min(desired, room[asset])
        if allowed and asset in STOCKS and allowed < round(signal["price"]*100)*row["rule"]["lot_size"]:
            allowed = 0
        if allowed < desired:
            status = "只按剩余缺口安排" if allowed else "配置缺口已缩小，继续预留"
        room[asset] -= allowed
        review = status == SCHD_REVIEW or not usable or (asset == "hstech" and status == "等待同口径最新估值")
        action = "execute" if allowed else "review" if review else "reserve"
        row.update(status=status, action=action, next_amount=allowed, review_amount=row["amount"] if review else 0, signal=signal)

    keys = {(row["flow_id"],row["batch"]) for row in plans}
    waiting = [ledger.yuan({"date":row["date"], "kind":row["kind"], "batch":row["batch"], "amount":row["amount"],
                            "status":"等待核对组合流动资金" if usable and row["date"].isoformat() <= snapshot["date"]
                            else "等待到账后的完整估值"}, ("amount",))
               for row in releases if row["date"] <= now and (row["flow_id"],row["batch"]) not in keys]
    calendar = [dict(id=f"plan:{item['kind']}:{item['period']}", date=item["due"], type="schedule",
                     kind=item["kind"], amount=item["amount"], status=item["status"]) for item in state["reminders"]]
    calendar.extend(dict(id=f"flow:{item['id']}",date=item["date"],type="flow",kind=item["kind"],amount=item["amount"])
                    for item in state["flows"])
    calendar.extend(dict(id=f"release:{row['flow_id']}:{row['batch']}",date=row["date"].isoformat(),
                         type="release",kind=row["kind"],batch=row["batch"],amount=row["amount"]/100,
                         status="已生成预算" if (row["flow_id"],row["batch"]) in keys else "待生成预算") for row in releases)
    calendar.extend(dict(id=f"reserve:{row['flow_id']}:{row['batch']}",date=row["created_day"],type="reserve",
                         kind=row["kind"],batch=row["batch"],amount=sum(row["allocations"].values())/100)
                    for row in plans if row["allocations"])
    calendar.extend(dict(id=f"kept:{row['flow_id']}:{row['batch']}",date=row["created_day"],type="kept",
                         kind=row["kind"],batch=row["batch"],amount=row["kept"]/100) for row in plans if row["kept"])
    calendar.extend(dict(id=f"fill:{row['id']}",date=row["day"],type="fill",asset=row["asset"],amount=row["amount"]/100,
                         flow_id=row["flow_id"],batch=row["batch"]) for row in fills)
    calendar.extend(dict(id=f"sell:{row['flow_id']}",date=row['day'],type='sell',asset='hstech',amount=row['amount']/100)
                    for row in plans if row['kind']=='hstech_sale')
    for plan in plans:
        for asset,budget in plan["allocations"].items():
            rule=execution_rule(asset,plan)
            if budget and rule["frequency"] == "weekly":
                calendar.extend(dict(id=f"{asset}-week:{plan['flow_id']}:{plan['batch']}:{item['date']}",
                    date=item['date'],type=f'{asset}_plan',asset=asset,amount=item['amount']/100)
                    for item in gold_schedule(date.fromisoformat(plan['day']),budget,rule["weekday"]))
    return dict(
        usable=usable, hstech=tactical, pending=[ledger.yuan(row,("amount","budget","paid","next_amount","review_amount")) for row in pending],
        reserved=sum(row["amount"] for row in pending)/100, bought=sum(row["amount"] for row in fills)/100,
        plans=plan_trace(plans, fills),
        calendar=sorted(calendar,key=lambda row:(row["date"],row["id"]),reverse=True), observations=observations, waiting=waiting,
        scenario=scenario(state) if not pending else None,
    )
