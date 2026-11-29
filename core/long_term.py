"""Independent long-term investing ledger and cash-flow calculations."""
from calendar import monthrange
from contextlib import closing, contextmanager
from datetime import date, datetime, timedelta, timezone
import json
from math import exp, fsum
from pathlib import Path
import sqlite3
from statistics import median

from core import long_term_research

ROOT = Path(__file__).resolve().parents[1]
DB = ROOT / "data" / "long_term_investing.sqlite"
RESEARCH = long_term_research.ARCHIVE
ASSETS = {
    "nasdaq": ("纳斯达克 100", 18, "全球权益"),
    "sp500": ("标普 500", 12, "全球权益"),
    "us_dividend": ("美股红利 · SCHD", 10, "全球权益"),
    "strategy": ("策略一 · D23", 12, "境内权益"),
    "yangtze": ("长江电力", 4, "境内权益"),
    "icbc": ("工商银行 A 股", 4, "境内权益"),
    "gold": ("黄金", 20, "分散资产"),
    "cash": ("人民币货基", 15, "核心流动资金"),
    "hstech": ("恒生科技 · 估值战术池", 5, "中港权益"),
    "other_cn": ("其他中港权益", 0, "待调整"),
}
DOMESTIC = {"strategy", "yangtze", "icbc", "other_cn", "hstech"}
DEFAULTS = dict(salary_amount=0, salary_day=31, bonus_amount=0, bonus_month=2, bonus_day=31)


def today():
    return datetime.now(timezone(timedelta(hours=8))).date()


@contextmanager
def connection():
    DB.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(DB, timeout=10)) as db:
        db.row_factory = sqlite3.Row
        with db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS snapshots (
                    day TEXT PRIMARY KEY, asset_values TEXT NOT NULL, reserve INTEGER NOT NULL, note TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS strategy_valuations (
                    day TEXT PRIMARY KEY, securities INTEGER NOT NULL, cash INTEGER NOT NULL,
                    available_cash INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS asset_valuations (
                    asset TEXT NOT NULL, day TEXT NOT NULL, value INTEGER NOT NULL,
                    PRIMARY KEY(asset, day)
                );
                CREATE TABLE IF NOT EXISTS fund_account_valuations (day TEXT PRIMARY KEY, asset_values TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS cashflows (
                    id TEXT PRIMARY KEY, day TEXT NOT NULL, kind TEXT NOT NULL, amount INTEGER NOT NULL,
                    period TEXT NOT NULL, note TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS settings (
                    id INTEGER PRIMARY KEY CHECK (id = 1), body TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS bonus_steps (
                    flow_id TEXT NOT NULL, batch INTEGER NOT NULL,
                    PRIMARY KEY(flow_id, batch)
                );
                CREATE TABLE IF NOT EXISTS manager_funding (flow_id TEXT PRIMARY KEY);
                CREATE TABLE IF NOT EXISTS manager_plans (
                    flow_id TEXT NOT NULL, batch INTEGER NOT NULL, day TEXT NOT NULL, valuation_day TEXT NOT NULL,
                    created_day TEXT NOT NULL, body TEXT NOT NULL, PRIMARY KEY(flow_id, batch)
                );
                CREATE TABLE IF NOT EXISTS manager_fills (
                    id TEXT PRIMARY KEY, flow_id TEXT, batch INTEGER, asset TEXT NOT NULL, day TEXT NOT NULL, amount INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS manager_observations (
                    asset TEXT NOT NULL, day TEXT NOT NULL, amount INTEGER NOT NULL, label TEXT NOT NULL, PRIMARY KEY(asset, day)
                );
                CREATE TABLE IF NOT EXISTS manager_signals (
                    asset TEXT NOT NULL, day TEXT NOT NULL, body TEXT NOT NULL, PRIMARY KEY(asset, day)
                );
            """)
            yield db


def write_snapshot(day, values, reserve, note):
    with connection() as db:
        db.execute("""INSERT INTO snapshots VALUES (?, ?, ?, ?)
                      ON CONFLICT(day) DO UPDATE SET
                      asset_values=excluded.asset_values,reserve=excluded.reserve,note=excluded.note""",
                   (day.isoformat(), json.dumps(values), reserve, note))


def write_strategy_valuation(day, securities, cash, available_cash):
    with connection() as db:
        db.execute("""INSERT INTO strategy_valuations VALUES (?, ?, ?, ?)
                      ON CONFLICT(day) DO UPDATE SET securities=excluded.securities,
                      cash=excluded.cash, available_cash=excluded.available_cash""",
                   (day.isoformat(), securities, cash, available_cash))


def write_asset_valuations(day, values):
    with connection() as db:
        db.executemany("""INSERT INTO asset_valuations (asset, day, value) VALUES (?, ?, ?)
                          ON CONFLICT(asset, day) DO UPDATE SET value=excluded.value""",
                       [(asset, day.isoformat(), value) for asset, value in values.items()])


def write_fund_account_valuation(day, values):
    with connection() as db:
        db.execute("INSERT OR REPLACE INTO fund_account_valuations VALUES (?, ?)", (day.isoformat(), json.dumps(values)))


def write_flow(key, day, kind, amount, period, note, available_for_planning=None):
    with connection() as db:
        db.execute("BEGIN IMMEDIATE")
        day = day.isoformat()
        if db.execute("SELECT 1 FROM manager_plans WHERE flow_id=?", (key,)).fetchone():
            saved = db.execute("SELECT day,kind,amount FROM cashflows WHERE id=?", (key,)).fetchone()
            if tuple(saved) != (day, kind, amount) or available_for_planning is False:
                raise ValueError("该笔资金已有执行清单，需要先核对预留和成交，再更正来源记录。")
        db.execute("""INSERT INTO cashflows VALUES (?, ?, ?, ?, ?, ?)
                      ON CONFLICT(id) DO UPDATE SET day=excluded.day,kind=excluded.kind,
                      amount=excluded.amount,period=excluded.period,note=excluded.note""",
                   (key, day, kind, amount, period, note))
        if available_for_planning:
            db.execute("INSERT OR IGNORE INTO manager_funding VALUES (?)", (key,))
        elif available_for_planning is False or kind not in {"salary", "bonus"}:
            db.execute("DELETE FROM manager_funding WHERE flow_id=?", (key,))
        if kind != "bonus":
            db.execute("DELETE FROM bonus_steps WHERE flow_id=?", (key,))


def delete_snapshot(day):
    with connection() as db:
        return db.execute("DELETE FROM snapshots WHERE day=?", (day.isoformat(),)).rowcount > 0


def delete_flow(key):
    with connection() as db:
        db.execute("BEGIN IMMEDIATE")
        if db.execute("SELECT 1 FROM manager_plans WHERE flow_id=?", (key,)).fetchone():
            raise ValueError("该笔资金已有执行清单，需要先核对预留和成交，再删除来源记录。")
        db.execute("DELETE FROM manager_funding WHERE flow_id=?", (key,))
        db.execute("DELETE FROM bonus_steps WHERE flow_id=?", (key,))
        return db.execute("DELETE FROM cashflows WHERE id=?", (key,)).rowcount > 0


def write_bonus_step(key, batch, complete):
    with connection() as db:
        db.execute("BEGIN IMMEDIATE")
        if db.execute("SELECT 1 FROM cashflows WHERE id=? AND kind='bonus'", (key,)).fetchone() is None:
            return False
        if complete:
            db.execute("INSERT OR IGNORE INTO bonus_steps VALUES (?, ?)", (key,batch))
        else:
            db.execute("DELETE FROM bonus_steps WHERE flow_id=? AND batch=?", (key,batch))
    return True


def write_settings(values):
    with connection() as db:
        db.execute("INSERT OR REPLACE INTO settings VALUES (1, ?)", (json.dumps(values),))


def signed(flow):
    return -flow["amount"] if flow["kind"] == "withdrawal" else flow["amount"]


def xirr(start, end, start_value, end_value, flows):
    if (end - start).days < 30 or start_value <= 0:
        return None, "需要相隔至少 30 天的快照，且期初市值大于零。"
    net = {start: -start_value, end: end_value}
    for flow in flows:
        day = date.fromisoformat(flow["date"])
        net[day] = net.get(day, 0) - signed(flow)
    cashflows = [(day, value) for day, value in sorted(net.items()) if value]
    signs = [value > 0 for _, value in cashflows]
    if sum(a != b for a, b in zip(signs, signs[1:])) != 1:
        return None, "当前现金流无法确定唯一资金加权年化。"
    points = [((day - start).days / 365.25, value) for day, value in cashflows]

    def npv(rate):
        exponents = [-rate * years for years, _ in points]
        offset = max(exponents)
        return fsum(value * exp(exponent - offset) for exponent, (_, value) in zip(exponents, points))

    low, high = -14., 9.
    if npv(low) <= 0 or npv(high) >= 0:
        return None, "资金加权年化超出可稳定计算的范围。"
    for _ in range(70):
        mid = (low + high) / 2
        if npv(mid) > 0:
            low = mid
        else:
            high = mid
    return exp((low + high) / 2) - 1, ""


def performance(snapshots, flows):
    if not snapshots:
        return [], dict(value=None, principal=None, gain=None, xirr=None, xirr_note="先记录一份持仓快照。", unreflected_flows=len(flows))
    first, latest = snapshots[0], snapshots[-1]
    start, end = (date.fromisoformat(item["date"]) for item in (first, latest))
    # Each close snapshot already includes any flows entered on that date.
    included = [flow for flow in flows if first["date"] < flow["date"] <= latest["date"]]
    timeline = []
    principal, index = first["value"], 0
    for snapshot in snapshots:
        while index < len(included) and included[index]["date"] <= snapshot["date"]:
            principal += signed(included[index])
            index += 1
        timeline.append(dict(date=snapshot["date"], value=snapshot["value"], principal=principal, gain=snapshot["value"]-principal))
    annual, reason = xirr(start, end, first["value"], latest["value"], included)
    return timeline, dict(
        **timeline[-1], xirr=annual, xirr_note=reason, start=first["date"], snapshots=len(snapshots),
        unreflected_flows=sum(flow["date"] > latest["date"] for flow in flows),
    )


def reminders(settings, flows, start, now):
    candidates = []
    for offset in range(-1, 3):
        month_index = now.year * 12 + now.month - 1 + offset
        year, month0 = divmod(month_index, 12)
        candidates.append(("salary", year, month0 + 1, settings["salary_day"]))
    for year in (now.year, now.year + 1):
        candidates.append(("bonus", year, settings["bonus_month"], settings["bonus_day"]))
    result = []
    for kind, year, month, day in candidates:
        due = date(year, month, min(day, monthrange(year, month)[1]))
        if due < now.replace(day=1) and (start is None or due < date.fromisoformat(start)):
            continue
        period = f"{year:04d}-{month:02d}"
        amount = settings[f"{kind}_amount"]
        if amount <= 0:
            continue
        paid = sum(flow["amount"] for flow in flows if flow["kind"] == kind and flow["period"] == period)
        status = "complete" if paid >= amount else "overdue" if due < now else "due" if due == now else "upcoming"
        result.append(dict(kind=kind, due=due.isoformat(), period=period, amount=amount, paid=paid,
                           remaining=max(0, amount-paid), status=status))
    return sorted(result, key=lambda item: (item["due"], item["kind"]))


def month_shift(day, offset):
    year, month0 = divmod(day.year * 12 + day.month - 1 + offset, 12)
    month = month0 + 1
    return date(year, month, min(day.day, monthrange(year, month)[1]))


def bonus_batches(flows, completed):
    batches = []
    for flow in reversed(flows):
        if flow["kind"] != "bonus":
            continue
        day = date.fromisoformat(flow["date"])
        for offset in range(3):
            due = month_shift(day, offset)
            step = offset+1
            batches.append(dict(id=flow["id"], batch=step, due=due.isoformat(), complete=(flow["id"],step) in completed))
    return batches


def state():
    with connection() as db:
        db.execute("BEGIN")
        snapshots = []
        for row in db.execute("SELECT * FROM snapshots ORDER BY day"):
            values = json.loads(row["asset_values"])
            snapshots.append(dict(date=row["day"], values=values, reserve=row["reserve"],
                                  value=sum(values.values()), note=row["note"]))
        strategy = db.execute("""SELECT day AS date, securities, cash, available_cash, securities+cash AS value
                                 FROM strategy_valuations ORDER BY day DESC LIMIT 1""").fetchone()
        assets = {row["asset"]: {"date": row["day"], "value": row["value"]/100}
                  for row in db.execute("""SELECT asset, day, value FROM asset_valuations AS valuation
                      WHERE day = (SELECT MAX(day) FROM asset_valuations WHERE asset = valuation.asset)""")}
        funds = db.execute("SELECT day,asset_values FROM fund_account_valuations ORDER BY day DESC LIMIT 1").fetchone()
        flows = [dict(id=row["id"], date=row["day"], kind=row["kind"], amount=row["amount"],
                      period=row["period"], note=row["note"]) for row in db.execute("SELECT * FROM cashflows ORDER BY day,id")]
        stored = db.execute("SELECT body FROM settings WHERE id=1").fetchone()
        completed = {tuple(row) for row in db.execute("SELECT flow_id,batch FROM bonus_steps")}
    settings = {**DEFAULTS, **(json.loads(stored["body"]) if stored else {})}
    timeline, summary = performance(snapshots, flows)
    now = today()
    return dict(
        today=now.isoformat(), snapshots=[{**s,"values":{k:v/100 for k,v in s["values"].items()},
                                         "value":s["value"]/100,"reserve":s["reserve"]/100} for s in snapshots],
        strategy_valuation=yuan(dict(strategy), ("securities", "cash", "available_cash", "value")) if strategy else None,
        asset_valuations=assets,
        known_asset_valuations=combine_valuations(assets, strategy, funds),
        flows=[{**f,"amount":f["amount"]/100} for f in flows],
        settings={key: value/100 if key.endswith("_amount") else value for key,value in settings.items()},
        timeline=[yuan(s, ("value","principal","gain")) for s in timeline],
        summary=yuan(summary, ("value","principal","gain")),
        reminders=[yuan(s, ("amount","paid","remaining")) for s in reminders(settings,flows,summary.get("start"),now)],
        bonus_batches=bonus_batches(flows,completed),
        assets=[dict(id=key,label=label,target=weight,group=group) for key,(label,weight,group) in ASSETS.items()],
        policy=dict(version="2026-11-14-icbc-confirmed", effective="2026-11-13",
                    confirmed_on="2026-11-14", bank_asset="icbc", cash_target=15,
                    hstech_target=5, entry_pe=22, exit_pe=25, funding_source="cash", hard_cap=False,
                    gold_frequency='weekly',gold_weekday=2,gold_confirmed_on='2026-11-18',
                    hstech_frequency='weekly',hstech_weekday=2),
    )


def combine_valuations(assets, strategy, funds):
    combined = dict(assets)
    if strategy:
        combined["strategy"] = {"date": strategy["date"], "value": strategy["value"]/100}
    if funds:
        day = funds["day"]
        for asset, cents in json.loads(funds["asset_values"]).items():
            other = combined.get(asset, {"date":day, "value":0})
            combined[asset] = {"date":max(day,other["date"]), "start_date":min(day,other["date"]),
                               "value":(round(other["value"]*100)+cents)/100, "fund_value":cents/100}
    return combined


def yuan(row, keys):
    return {**row, **{key:row[key]/100 for key in keys if row.get(key) is not None}}


def split(amount, gaps):
    if amount == 0:
        return dict.fromkeys(gaps, 0)
    total = sum(gaps.values())
    ratios = {key:divmod(amount*gap,total) for key,gap in gaps.items()}
    result = {key:parts[0] for key,parts in ratios.items()}
    residual = amount - sum(result.values())
    for key in sorted(ratios, key=lambda k: ratios[k][1], reverse=True)[:residual]:
        result[key] += 1
    return result


def latest_snapshot():
    with connection() as db:
        row = db.execute("SELECT day,asset_values FROM snapshots ORDER BY day DESC LIMIT 1").fetchone()
    if row is None:
        return None
    return row["day"], json.loads(row["asset_values"])


def allocation(amount):
    snapshot = latest_snapshot()
    if snapshot is None:
        return None
    day, values = snapshot
    return {"date": day, **allocation_from_values(amount, values)}


def allocation_from_values(amount, saved):
    guide = contribution_guide(saved, {}, amount, kind="salary", arrival=today(), batch=1, from_cash=False)
    amounts = dict(guide["amounts"])
    amounts["cash"] = round(amounts["cash"] + guide["unallocated_cash"], 2)
    return dict(amounts=amounts, after=guide["after"])


def contribution_releases(kind, amount, arrival):
    count = 3 if kind == "bonus" else 1
    portion, remainder = divmod(amount, count)
    return [dict(batch=i + 1, date=month_shift(arrival, i), amount=portion + (i < remainder)) for i in range(count)]


def contribution_guide(values, reserved, amount, *, kind, arrival, batch, from_cash):
    releases = contribution_releases(kind, amount, arrival)
    release = releases[batch - 1]
    budget = release["amount"]

    holdings = {key: values.get(key, 0) for key in ASSETS}
    start = {key: value + reserved.get(key, 0) for key, value in holdings.items()}
    start["cash"] -= sum(reserved.values())
    available = start["cash"] - (budget if from_cash else 0)
    if available < 0:
        raise ValueError("已预留金额与从账本划出的本批预算超过组合流动资金余额。")
    total_before = sum(start.values())
    start["cash"] = available
    total_after = sum(start.values()) + budget

    paused = {key: "overweight" for key, (_, target, _) in ASSETS.items()
              if holdings[key] * 100 > total_before * target or (key != "cash" and start[key] * 100 > total_before * target)}
    gaps = {key: max(0, (total_after * target - start[key] * 100) // 100) if key not in paused else 0
            for key, (_, target, _) in ASSETS.items()}
    # Each sleeve gets its own target gap; concentration is reported, not a funding gate.
    assigned = min(budget, sum(gaps.values()))
    amounts = split(assigned, gaps)
    unallocated = budget - assigned
    return dict(
        releases=[yuan(item, ("amount",)) for item in releases],
        schd_deadline=month_shift(release["date"], 3),
        amounts={key: value / 100 for key, value in amounts.items()},
        paused=paused, unallocated_cash=unallocated / 100, projected_total=total_after / 100,
        after={key: (value + amounts[key] + (unallocated if key == "cash" else 0)) / total_after * 100
               if total_after else 0 for key, value in start.items()},
    )


def research():
    raw = long_term_research.read_published()
    windows = raw["windows"]
    primary = "按缺口补仓"
    last = windows["到2026年"][0]
    latest = windows["到2026年"][6]
    short = []
    for label in ("固定5年", "固定10年"):
        rows = [row["model"][primary] for row in windows[label]]
        short.append(dict(label=label, count=len(rows), mwr=median(row["mwr"] for row in rows),
                          mdd=max(row["mdd"] for row in rows)))
    keys = ("principal","gain","wealth","mwr","twr","mdd","sharpe")
    compared = {primary,"全纳指","全标普","全美股红利","长电工行各半"}
    samples = {
        term: [dict(start=window["start"], end=window["end"],
                    records=[dict(name=name, **{key:row[key] for key in keys})
                             for name,row in window["model"].items() if name in compared])
               for window in windows[label]]
        for term, label in (("5","固定5年"),("10","固定10年"))
    }
    return dict(start=last["start"],end=last["end"], cohorts=short,
                samples=samples,
                records=[dict(name=name, **{key:row[key] for key in keys}, path=row["path"])
                         for name,row in last["model"].items()
                         if name in compared],
                archive={key:latest["archive"][primary][key] for key in keys})
