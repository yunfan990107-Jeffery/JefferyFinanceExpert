""""""
import sqlite3
from pathlib import Path
DB = Path(__file__).resolve().parent.parent / "data" / "market_data.sqlite"
def _conn(): return sqlite3.connect(str(DB))
def init_tables():
    c=_conn()
    c.executescript("""
        CREATE TABLE IF NOT EXISTS portfolio_positions (
            id INTEGER PRIMARY KEY AUTOINCREMENT, code TEXT, name TEXT NOT NULL,
            type TEXT NOT NULL, category TEXT NOT NULL,
            cost REAL, quantity REAL, unit TEXT DEFAULT '股',
            tag2 TEXT DEFAULT '', tag3 TEXT DEFAULT '',
            created_at TEXT, updated_at TEXT);
        CREATE TABLE IF NOT EXISTS portfolio_targets (
            category TEXT PRIMARY KEY, target_pct REAL);
        INSERT OR IGNORE INTO portfolio_targets VALUES ('权益',50),('固收',15),('商品',15),('现金',20);
    """)
    try:
        c.execute("ALTER TABLE portfolio_positions ADD COLUMN tag2 TEXT DEFAULT ''")
    except: pass
    try:
        c.execute("ALTER TABLE portfolio_positions ADD COLUMN tag3 TEXT DEFAULT ''")
    except: pass
    c.commit();c.close()
def _latest_close(code):
    if not code: return None
    c=_conn()
    r=c.execute("SELECT close FROM daily_k WHERE code=? ORDER BY date DESC LIMIT 1",(code,)).fetchone()
    c.close()
    return r[0] if r else None

def _prev_close(code):
    """昨日收盘价，用于计算日涨跌幅"""
    if not code: return None
    c=_conn()
    r=c.execute("SELECT close FROM daily_k WHERE code=? ORDER BY date DESC LIMIT 2",(code,)).fetchall()
    c.close()
    if len(r) >= 2: return r[1][0]
    return None
def get_portfolio():
    c=_conn()
    pos=[]
    for row in c.execute("SELECT id,code,name,type,category,cost,quantity,unit,tag2,tag3 FROM portfolio_positions ORDER BY category, code").fetchall():
        pid,code,name,typ,cat,cost,qty,unit,tag2,tag3=row
        close=_latest_close(code) if code else (cost or 0)
        prev=_prev_close(code)
        day_chg=round((close-prev)/prev*100,2) if close and prev and prev>0 else 0
        mkt=qty*close if close else qty*(cost or 0)
        pnl_pct=(close-cost)/cost*100 if cost and cost>0 and close else 0
        pos.append(dict(id=pid,code=code,name=name,type=typ,category=cat,cost=cost,quantity=qty,unit=unit,tag2=tag2 or '',tag3=tag3 or '',close=close,market_value=round(mkt,2),pnl_pct=round(pnl_pct,2),day_change=day_chg))
    tv=sum(p['market_value'] for p in pos)
    tc=sum((p['quantity']or 0)*(p['cost']or 0) for p in pos)
    tgts={r[0]:r[1] for r in c.execute("SELECT * FROM portfolio_targets").fetchall()}
    dev=[]
    for cat,tgt in tgts.items():
        cv=sum(p['market_value'] for p in pos if p['category']==cat)
        ap=round(cv/tv*100,1) if tv else 0
        dev.append(dict(category=cat,target_pct=tgt,actual_pct=ap,diff=round(ap-tgt,1)))
    c.close()
    return dict(positions=pos,targets=dev,summary=dict(total_value=round(tv,2),total_cost=round(tc,2),total_pnl=round(tv-tc,2),total_pnl_pct=round((tv-tc)/tc*100,2) if tc else 0))


def attribution(position: dict, linked_judgment: dict | None) -> dict:
    """Separate judgment quality from execution quality for one position."""
    pnl_pct = float(position.get("pnl_pct") or 0)
    if not linked_judgment:
        return {
            "judgment_correct": None,
            "judgment_score": None,
            "execution_quality": "无关联",
            "pnl_pct": pnl_pct,
            "note": "该持仓未关联投资判断，暂时无法完成判断归因。",
        }

    actual_result = str(linked_judgment.get("actual_result") or "").strip()
    judgment_correct = actual_result in {"正确", "部分"}
    confidence = min(100.0, max(0.0, float(linked_judgment.get("confidence") or 0))) / 100
    actual = 1.0 if judgment_correct else 0.0
    judgment_score = round((1 - (confidence - actual) ** 2) * 100, 2)

    if judgment_correct:
        execution_quality = "好" if pnl_pct >= 0 else "执行问题"
    else:
        execution_quality = "幸运" if pnl_pct > 0 else "一致"

    return {
        "judgment_correct": judgment_correct,
        "judgment_score": judgment_score,
        "execution_quality": execution_quality,
        "pnl_pct": pnl_pct,
        "note": f"判断{actual_result or '结果未知'}，持仓收益率 {pnl_pct:.2f}%。",
    }


def portfolio_attribution(positions: list[dict], judgments: dict[str, dict]) -> dict:
    """Aggregate judgment and execution attribution for a portfolio."""
    details = []
    execution_summary: dict[str, int] = {}
    scores = []

    for position in positions:
        judgment_id = position.get("linked_judgment_id")
        result = attribution(position, judgments.get(judgment_id) if judgment_id else None)
        details.append(result)
        quality = result["execution_quality"]
        execution_summary[quality] = execution_summary.get(quality, 0) + 1
        if result["judgment_score"] is not None:
            scores.append(result["judgment_score"])

    return {
        "total_positions": len(positions),
        "with_link": len(scores),
        "without_link": len(positions) - len(scores),
        "avg_judgment_score": round(sum(scores) / len(scores), 2) if scores else None,
        "execution_summary": execution_summary,
        "details": details,
    }
