"""FastAPI 薄 API 层 —— 给 Web 前端提供数据接口。

启动：uvicorn api.main:app --reload --port 8000
所有业务逻辑复用 core/ 层，这里只做 HTTP 转接 + CORS。
"""
from __future__ import annotations

import sys
import logging
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from fastapi import BackgroundTasks, FastAPI, HTTPException, Query, status
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel

from core import data_fetcher, intel, calibration, portfolio
from core.feishu_client import FeishuClient
from core.config import config
from core.stock_research import research_stock
from core.research_zg import build_zg_bundle, run_screeners
from core.research_snapshot import ProjectDataProvider
from core.research_service import ResearchService
from core.research_store import ResearchStore

logger = logging.getLogger(__name__)

app = FastAPI(title="PrivateFinanceExpert API", version="0.1.0")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

_market_db = Path(__file__).resolve().parent.parent / "data" / "market_data.sqlite"
research_store = ResearchStore(_market_db)
research_service = ResearchService(ProjectDataProvider(_market_db), research_store)


class ResearchStartRequest(BaseModel):
    risk_profile: str = "balanced"

fc = FeishuClient()


@app.on_event("startup")
def warmup_cache():
    """启动时预拉持仓股 K 线，预热 SQLite 缓存。后续请求毫秒级返回。"""
    import logging
    log = logging.getLogger("uvicorn")
    try:
        positions = fc.list_records(config.table_portfolio)
        codes = {p.get("code") for p in positions if p.get("code")}
        log.info(f"预热 K 线缓存：{len(codes)} 只持仓股...")
        for code in codes:
            data_fetcher.get_kline(code, days=60)
        log.info("K 线缓存预热完成")
    except Exception as e:
        log.warning(f"缓存预热跳过: {e}")


# ═══════════════════════════════════════════════════════════════════
# 市场概览
# ═══════════════════════════════════════════════════════════════════


@app.get("/api/market/overview")
def market_overview():
    """市场全局统计（涨跌家数等）。"""
    try:
        import akshare as ak
        df = ak.stock_zh_a_spot_em()
        up_count = int((df["涨跌幅"] > 0).sum())
        down_count = int((df["涨跌幅"] < 0).sum())
        flat_count = int((df["涨跌幅"] == 0).sum())
        return {
            "data": {
                "up_count": up_count,
                "down_count": down_count,
                "flat_count": flat_count,
                "total": len(df),
            }
        }
    except Exception as e:
        return {"data": None, "error": str(e)}


# ═══════════════════════════════════════════════════════════════════
# 新闻/信息
# ═══════════════════════════════════════════════════════════════════

@app.get("/api/news")
def get_news(keyword: str = "A股", limit: int = 10):
    """获取并处理新闻（含 AI 分级）。"""
    results = intel.fetch_and_process(keyword, limit=limit)
    return {"data": results}


@app.get("/api/news/raw")
def get_news_raw(keyword: str = "A股", limit: int = 20):
    """获取原始新闻（不经过 AI 分级，节省 token）。"""
    news = data_fetcher.get_news(keyword, limit=limit)
    return {"data": news}


# ═══════════════════════════════════════════════════════════════════
# 判断 & 复盘
# ═══════════════════════════════════════════════════════════════════

@app.get("/api/judgments")
def get_judgments(status: str = None):
    """获取判断列表（可选按状态筛选）。"""
    try:
        records = fc.list_records(config.table_judgments)
    except Exception as e:
        return {"data": [], "error": str(e)}

    results = []
    for r in records:
        f = r.get("fields", {})
        item = {
            "record_id": r.get("record_id", ""),
            "target": f.get("target", ""),
            "direction": f.get("direction", ""),
            "confidence": f.get("confidence", 0),
            "horizon": f.get("horizon", ""),
            "basis": f.get("basis", ""),
            "falsify": f.get("falsify", ""),
            "verify_date": f.get("verify_date", ""),
            "actual_result": f.get("actual_result", ""),
            "brier_score": f.get("brier_score", None),
            "status": f.get("status", "待验证"),
            "created": f.get("created", ""),
        }
        if status and item["status"] != status:
            continue
        results.append(item)

    return {"data": results}


@app.get("/api/judgments/due")
def get_due_judgments():
    """获取到期待复盘的判断。"""
    try:
        records = fc.get_due_judgments(config.table_judgments)
        return {"data": records}
    except Exception as e:
        return {"data": [], "error": str(e)}


@app.post("/api/judgments")
def create_judgment(body: dict):
    """创建新判断。"""
    from core.calibration import make_verify_date
    from datetime import date as dt_date

    fields = {
        "target": body.get("target", ""),
        "direction": body.get("direction", ""),
        "confidence": int(body.get("confidence", 50)),
        "horizon": body.get("horizon", "1周"),
        "basis": body.get("basis", ""),
        "falsify": body.get("falsify", ""),
        "status": "待验证",
        "created": dt_date.today().isoformat(),
        "verify_date": make_verify_date(body.get("horizon", "1周")),
    }
    try:
        record_id = fc.add_record(config.table_judgments, fields)
        return {"record_id": record_id}
    except Exception as e:
        return {"error": str(e)}


# ═══════════════════════════════════════════════════════════════════
# 校准
# ═══════════════════════════════════════════════════════════════════

@app.get("/api/calibration/summary")
def calibration_summary():
    """获取校准统计。"""
    try:
        records = fc.list_records(config.table_judgments)
    except Exception as e:
        return {"data": None, "error": str(e)}

    judgments = []
    for r in records:
        f = r.get("fields", {})
        if f.get("brier_score") is not None:
            judgments.append({
                "confidence": f.get("confidence", 50),
                "actual_result": f.get("actual_result", ""),
                "brier_score": f.get("brier_score"),
                "target": f.get("target", ""),
            })

    if not judgments:
        return {"data": {"avg_brier": None, "count": 0, "buckets": []}}

    summary = calibration.calibration_summary(judgments)
    bias = calibration.detect_bias_by_target(judgments)

    return {
        "data": {
            **summary,
            "bias_by_target": bias,
        }
    }


# ═══════════════════════════════════════════════════════════════════
# 个股研究
# ═══════════════════════════════════════════════════════════════════


@app.post("/api/research/ai/{code}/start", status_code=status.HTTP_202_ACCEPTED)
async def start_ai_research(
    code: str,
    request: ResearchStartRequest,
    background_tasks: BackgroundTasks,
):
    """Queue a strict AI research job; all business logic stays in the service."""
    clean_code = code.strip()
    if len(clean_code) != 6 or not clean_code.isdigit():
        raise HTTPException(status_code=422, detail="股票代码必须为 6 位数字")
    if request.risk_profile not in {"conservative", "balanced", "aggressive"}:
        raise HTTPException(status_code=422, detail="不支持的风险偏好")
    job = research_service.queue(clean_code)
    background_tasks.add_task(
        research_service.run,
        clean_code,
        request.risk_profile,
        job_id=job.job_id,
    )
    return {"data": {"job_id": job.job_id, "status": job.status}}


@app.get("/api/research/ai/jobs/{job_id}")
def get_ai_research_job(job_id: str):
    job = research_store.get_job(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="分析任务不存在")
    return {
        "data": job.model_dump(
            mode="json",
            include={"job_id", "status", "stage", "progress", "report_id", "error"},
        )
    }


@app.get("/api/research/ai/{code}/current")
def get_current_ai_research(code: str):
    report = research_service.get_current_report(code)
    if report is None:
        raise HTTPException(status_code=404, detail="暂无有效研报")
    return {"data": report.model_dump(mode="json")}


@app.get("/api/research/ai/{code}/history")
def get_ai_research_history(code: str):
    return {"data": research_store.list_history(code)}

@app.get("/api/research/{code}")
def stock_research(code: str):
    """Deprecated legacy research endpoint; retained until the UI migration."""
    try:
        report = research_stock(code)
        return {"data": report}
    except Exception as e:
        return {"data": None, "error": str(e)}


@app.get("/api/stock/price/{code}")
def stock_price(code: str):
    """获取个股最新价格。"""
    result = data_fetcher.get_price(code)
    return {"data": result}


@app.get("/api/stock/kline/{code}")
def stock_kline(code: str, days: int = 60):
    """获取个股K线。"""
    result = data_fetcher.get_kline(code, days=days)
    return {"data": result}


@app.get("/api/market/indices")
def market_indices():
    """获取主要指数行情（从 daily_k 取最新 close）。"""
    import sqlite3
    from pathlib import Path
    db = Path(__file__).resolve().parent.parent / "data" / "market_data.sqlite"
    conn = sqlite3.connect(str(db))
    index_map = {
        "000001": ("上证指数",  "A股", 3000, 5000),
        "399001": ("深证成指",  "A股", 10000, 20000),
        "399006": ("创业板指",  "A股", 2000, 5000),
        "000688": ("科创50",   "A股", 1000, 3000),
        "000300": ("沪深300",   "A股", 3000, 6000),
        "000016": ("上证50",   "A股", 2000, 3500),
    }
    result = []
    for code, (name, market, lo, hi) in index_map.items():
        row = conn.execute(
            "SELECT close, date FROM daily_k WHERE code=? ORDER BY date DESC LIMIT 2",
            (code,),
        ).fetchall()
        if row and len(row) >= 2 and lo <= row[0][0] <= hi:
            latest, prev = row[0][0], row[1][0]
            pct = round((latest - prev) / prev * 100, 2)
            result.append({"name": name, "code": code, "price": round(latest, 2), "change_pct": pct, "market": market})
        elif row and lo <= row[0][0] <= hi:
            result.append({"name": name, "code": code, "price": round(row[0][0], 2), "change_pct": 0, "market": market})
    conn.close()
    return {"data": result}


@app.get("/api/stock/fundamentals/{code}")
def stock_fundamentals(code: str):
    """获取个股基本面。"""
    result = data_fetcher.get_fundamentals(code)
    return {"data": result}


@app.get("/api/stock/search")
def stock_search(q: str = ""):
    """按名称或代码搜索股票，返回 [{code, name}, ...]"""
    if len(q) < 1:
        return {"data": []}
    result = data_fetcher.search_stock(q)
    return {"data": result}


@app.get("/api/stock/info/{code}")
def stock_info(code: str):
    """获取单只股票基本信息（名称、现价、类型）"""
    import sqlite3
    from pathlib import Path
    db = Path(__file__).resolve().parent.parent / "data" / "market_data.sqlite"
    conn = sqlite3.connect(str(db))
    # 去除 sh/sz/bj 前缀
    raw = code.replace("sh","").replace("sz","").replace("bj","")
    # 获取名称
    name_row = conn.execute(
        "SELECT name FROM stock_list WHERE REPLACE(REPLACE(REPLACE(code,'sh',''),'sz',''),'bj','') = ?", (raw,)
    ).fetchone()
    name = name_row[0] if name_row else raw
    # 获取最新收盘价
    close_row = conn.execute(
        "SELECT close FROM daily_k WHERE code=? ORDER BY date DESC LIMIT 1", (raw,)
    ).fetchone()
    close = close_row[0] if close_row else 0
    # 推断类型
    if raw.startswith(("51","56","58","159","16","513")):
        tp = "ETF"
    elif raw.startswith(("5","6","0","2","3")):
        tp = "股票"
    else:
        tp = ""
    conn.close()
    return {"data": {"code": raw, "name": name, "close": close, "type": tp}}


# ═══════════════════════════════════════════════════════════════════
# 概念板块
# ═══════════════════════════════════════════════════════════════════

@app.get("/api/concept/stock/{code}")
def stock_concepts(code: str):
    """查询股票所属概念板块。"""
    result = data_fetcher.get_stock_concepts(code)
    return {"data": result}


@app.get("/api/stock/industries")
def stock_industries():
    """返回所有行业名称列表。"""
    import sqlite3 as _sq
    from pathlib import Path
    db = Path(__file__).resolve().parent.parent / "data" / "market_data.sqlite"
    conn = _sq.connect(db)
    rows = conn.execute("SELECT DISTINCT industry FROM stock_industry WHERE industry != '' ORDER BY industry").fetchall()
    conn.close()
    return {"data": [r[0] for r in rows]}


@app.get("/api/stock/industry/{code}")
def stock_industry(code: str):
    """查询股票所属行业板块。"""
    import sqlite3 as _sq
    from pathlib import Path
    db = Path(__file__).resolve().parent.parent / "data" / "market_data.sqlite"
    conn = _sq.connect(db)
    rows = conn.execute("SELECT industry FROM stock_industry WHERE code=?", (code,)).fetchall()
    conn.close()
    return {"data": [r[0] for r in rows]}


@app.get("/api/concept/{code}/stocks")
def concept_stocks(code: str):
    """查询概念板块成分股。"""
    result = data_fetcher.get_concept_stocks(code)
    return {"data": result}


@app.get("/api/concept/{code}/kline")
def concept_kline(code: str, days: int = 60):
    """查询概念板块日K线。"""
    result = data_fetcher.get_concept_kline(code, days=days)
    return {"data": result}


@app.get("/api/concept/fund_flow")
def concept_fund_flow(concept_code: str = "", limit: int = 30):
    """查询概念板块资金流向。"""
    result = data_fetcher.get_concept_fund_flow(concept_code, limit=limit)
    return {"data": result}


@app.post("/api/screen")
def zg_screen(body: dict):
    """Z 哥选股检索。body: {rules: ["B1","红砖"]}"""
    rules = body.get("rules", [])
    if not rules:
        return {"data": []}
    import sqlite3
    from pathlib import Path
    from collections import defaultdict
    db = Path(__file__).resolve().parent.parent / "data" / "market_data.sqlite"
    conn = sqlite3.connect(str(db))
    placeholders = ",".join("?" for _ in rules)
    rows = conn.execute(
        f"SELECT z.code, z.rule_name, z.score, z.details, "
        f"COALESCE(s.name, z.code) as name, "
        f"COALESCE(sl.close, 0) as close, COALESCE(sl.date, '') as date, "
        f"COALESCE(i.industry, '') as industry, "
        f"COALESCE(c.concepts, '') as concepts "
        f"FROM zg_signals z "
        f"LEFT JOIN (SELECT REPLACE(REPLACE(REPLACE(code,'sh',''),'sz',''),'bj','') as code, name FROM stock_list) s ON z.code = s.code "
        f"LEFT JOIN (SELECT code, close, date FROM daily_k WHERE (code,date) IN (SELECT code, MAX(date) FROM daily_k GROUP BY code)) sl ON z.code = sl.code "
        f"LEFT JOIN stock_industry i ON z.code = i.code "
        f"LEFT JOIN (SELECT code, GROUP_CONCAT(concept_name, '|') as concepts FROM stock_concept GROUP BY code) c ON z.code = c.code "
        f"WHERE z.rule_name IN ({placeholders}) AND z.date=(SELECT MAX(date) FROM zg_signals) "
        f"ORDER BY z.code",
        rules,
    ).fetchall()
    merged = defaultdict(lambda: {"rules": [], "scores": {}, "details": {}, "name": "", "close": 0, "date": "", "industry": "", "concepts": ""})
    for r in rows:
        code, rule, score, det, name, close, date, industry, concepts = r[0], r[1], r[2], r[3], r[4], r[5], r[6], r[7], r[8]
        merged[code]["name"] = name
        merged[code]["close"] = close
        merged[code]["date"] = date
        merged[code]["industry"] = industry or ""
        merged[code]["concepts"] = concepts or ""
        merged[code]["rules"].append(rule)
        merged[code]["scores"][rule] = score
        merged[code]["details"][rule] = det
    # 只保留匹配了全部选中规则的股票（AND 交集，非 OR 并集）
    merged = {c: v for c, v in merged.items() if len(v["rules"]) == len(rules)}
    conn.close()
    return {"data": [
        {"code": c, "name": v["name"], "close": v["close"], "date": v["date"],
         "industry": v["industry"], "concepts": v["concepts"],
         "rules": v["rules"], "scores": v["scores"], "details": v["details"]}
        for c, v in sorted(merged.items())
    ]}


@app.get("/api/zg/{code}")
def zg_analysis(code: str):
    """个股 Z 哥战法分析。"""
    try:
        frame = _load_zg_frame(code)
        if len(frame) < 60:
            return {"data": {"error": "数据不足"}}
        screener_results = run_screeners(code, frame)
        bundle = build_zg_bundle(
            code,
            frame,
            screener_results=screener_results,
        )
    except ValueError as exc:
        logger.warning("Z Ge analysis rejected for %s: %s", code, exc)
        raise HTTPException(status_code=422, detail="Z Ge analysis data is invalid") from exc
    return {"data": bundle}


def _load_zg_frame(code: str):
    """Load one K-line frame, retaining an absent legacy amount column as absent."""
    import sqlite3

    import pandas as pd

    db = Path(__file__).resolve().parent.parent / "data" / "market_data.sqlite"
    conn = sqlite3.connect(str(db))
    try:
        table_columns = {
            row[1] for row in conn.execute("PRAGMA table_info(daily_k)").fetchall()
        }
        columns = ["date", "open", "high", "low", "close", "volume"]
        if "amount" in table_columns:
            columns.append("amount")
        rows = conn.execute(
            f"SELECT {', '.join(columns)} FROM daily_k "
            "WHERE code=? ORDER BY date",
            (code,),
        ).fetchall()
    finally:
        conn.close()
    return pd.DataFrame(rows, columns=columns)


from core.portfolio import init_tables as _init_pt, get_portfolio as _get_pt

_init_pt()


@app.get("/api/portfolio")
def portfolio_get():
    return {"data": _get_pt()}


@app.post("/api/portfolio/add")
def portfolio_add(body: dict):
    import sqlite3
    from pathlib import Path
    db = Path(__file__).resolve().parent.parent / "data" / "market_data.sqlite"
    c = sqlite3.connect(str(db))
    c.execute(
        "INSERT INTO portfolio_positions (code,name,type,category,cost,quantity,unit,tag2,tag3,created_at,updated_at) VALUES (?,?,?,?,?,?,?,?,?,date('now'),date('now'))",
        (body.get("code", ""), body.get("name"), body.get("type"), body.get("category"),
         body.get("cost"), body.get("quantity"), body.get("unit", "股"), body.get("tag2", ""), body.get("tag3", "")),
    )
    c.commit(); c.close()
    return {"ok": True}


@app.post("/api/portfolio/adjust/{pid}")
def portfolio_adjust(pid: int, body: dict):
    import sqlite3
    from pathlib import Path
    db = Path(__file__).resolve().parent.parent / "data" / "market_data.sqlite"
    c = sqlite3.connect(str(db))
    row = c.execute("SELECT quantity, cost FROM portfolio_positions WHERE id=?", (pid,)).fetchone()
    if not row:
        c.close(); return {"ok": False, "error": "not found"}
    old_qty, old_cost = row
    action = body.get("action", "buy")
    qty = body.get("quantity", 0)
    price = body.get("price", 0)
    if action == "buy":
        new_qty = old_qty + qty
        new_cost = (old_cost * old_qty + price * qty) / new_qty if new_qty else old_cost
    else:
        new_qty = max(0, old_qty - qty)
        new_cost = old_cost
    c.execute("UPDATE portfolio_positions SET quantity=?, cost=?, updated_at=date('now') WHERE id=?", (new_qty, new_cost, pid))
    c.commit(); c.close()
    return {"ok": True}


@app.delete("/api/portfolio/{pid}")
def portfolio_delete(pid: int):
    import sqlite3
    from pathlib import Path
    db = Path(__file__).resolve().parent.parent / "data" / "market_data.sqlite"
    c = sqlite3.connect(str(db))
    c.execute("DELETE FROM portfolio_positions WHERE id=?", (pid,))
    c.commit(); c.close()
    return {"ok": True}


@app.put("/api/portfolio/targets")
def portfolio_targets(body: dict):
    import sqlite3
    from pathlib import Path
    db = Path(__file__).resolve().parent.parent / "data" / "market_data.sqlite"
    c = sqlite3.connect(str(db))
    c.execute("DELETE FROM portfolio_targets")  # 全量替换
    for cat, pct in body.items():
        c.execute("INSERT INTO portfolio_targets VALUES (?,?)", (cat, pct))
    c.commit(); c.close()
    return {"ok": True}


@app.get("/api/portfolio/tags")
def portfolio_tags():
    """获取标签库（L2地域/L3策略/L4行业）"""
    import sqlite3
    from pathlib import Path
    db = Path(__file__).resolve().parent.parent / "data" / "market_data.sqlite"
    conn = sqlite3.connect(str(db))
    conn.execute("CREATE TABLE IF NOT EXISTS portfolio_tag_pool (level TEXT, name TEXT, PRIMARY KEY(level, name))")
    rows = conn.execute("SELECT level, name FROM portfolio_tag_pool ORDER BY level, name").fetchall()
    conn.close()
    result = {}
    for lv, nm in rows:
        result.setdefault(lv, []).append(nm)
    return {"data": result}


@app.post("/api/portfolio/tags")
def portfolio_tags_save(body: dict):
    """全量保存标签库 {level: [name, ...]}"""
    import sqlite3
    from pathlib import Path
    db = Path(__file__).resolve().parent.parent / "data" / "market_data.sqlite"
    conn = sqlite3.connect(str(db))
    conn.execute("CREATE TABLE IF NOT EXISTS portfolio_tag_pool (level TEXT, name TEXT, PRIMARY KEY(level, name))")
    conn.execute("DELETE FROM portfolio_tag_pool")
    for lv, names in body.items():
        for nm in names:
            conn.execute("INSERT OR IGNORE INTO portfolio_tag_pool VALUES (?,?)", (lv, nm))
    conn.commit(); conn.close()
    return {"ok": True}


@app.get("/api/portfolio/curve")
def portfolio_curve(type: str = "全部", days: int = 90):
    """收益曲线：返回每日持仓总市值 [{date, value}, ...]"""
    import sqlite3
    from pathlib import Path
    db = Path(__file__).resolve().parent.parent / "data" / "market_data.sqlite"
    conn = sqlite3.connect(str(db))
    # 获取持仓
    rows = conn.execute("SELECT code, type, quantity FROM portfolio_positions WHERE code != ''").fetchall()
    # 按 type 过滤
    if type != "全部":
        rows = [r for r in rows if r[1] == type]
    if not rows:
        conn.close(); return {"data": []}
    # 获取所有相关日期的市值
    codes = list(set(r[0] for r in rows if r[0]))
    qty_map = {r[0]: r[2] for r in rows if r[0]}
    if not codes:
        conn.close(); return {"data": []}
    placeholders = ",".join("?" * len(codes))
    prices = conn.execute(
        f"SELECT code, date, close FROM daily_k WHERE code IN ({placeholders}) ORDER BY date",
        codes
    ).fetchall()
    # 按日期聚合
    from collections import defaultdict
    daily = defaultdict(float)
    for code, date, close in prices:
        daily[date] += qty_map.get(code, 0) * (close or 0)
    # 排序并取最近 days 天
    sorted_dates = sorted(daily.keys())[-days:]
    result = [{"date": d, "value": round(daily[d], 2)} for d in sorted_dates]
    conn.close()
    return {"data": result}


# ═══════════════════════════════════════════════════════════════════
# 数据同步
# ═══════════════════════════════════════════════════════════════════

import subprocess as _sp, threading as _th

_sync_status = {"running": False, "stage": "", "log": [], "done": False, "pct1": 0, "pct2": 0}

def _run_sync():
    global _sync_status
    _sync_status = {"running": True, "stage": "启动中…", "log": [], "done": False, "pct1": 0, "pct2": 0}
    try:
        # 智能检测需要补多少天
        import sqlite3 as _sq
        db = str(Path(__file__).resolve().parent.parent / "data" / "market_data.sqlite")
        conn = _sq.connect(db)
        latest = conn.execute("SELECT MAX(date) FROM daily_k WHERE CAST(SUBSTR(date,1,4) AS INTEGER) < 2030").fetchone()[0] or "2000-01-01"
        conn.close()
        from datetime import date as _date
        gap = (_date.today() - _date.fromisoformat(latest)).days if latest else 365
        days = max(1, min(gap + 3, 365))  # 至少1天，最多365天，加3天缓冲
        _sync_status["log"].append(f"最新数据: {latest}，需补 {days} 天")
        proc = _sp.Popen(
            [sys.executable, str(Path(__file__).resolve().parent.parent / "scripts" / "sync_daily.py"), "--days", str(days)],
            stdout=_sp.PIPE, stderr=_sp.STDOUT, text=True, bufsize=1,
            cwd=str(Path(__file__).resolve().parent.parent)
        )
        for line in iter(proc.stdout.readline, ''):
            line = line.strip()
            if not line: continue
            _sync_status["log"].append(line)
            if len(_sync_status["log"]) > 100: _sync_status["log"] = _sync_status["log"][-100:]
            # Parse progress: "[200/7368] 3%"
            import re
            m1 = re.search(r'\[(\d+)/(\d+)\].*?(\d+)%', line)
            if m1:
                cur, total, pct = int(m1.group(1)), int(m1.group(2)), int(m1.group(3))
                if total > 100:  # 个股K线
                    _sync_status["stage"] = "个股/指数K线"
                    _sync_status["pct1"] = pct
                else:  # 概念板块
                    _sync_status["stage"] = "板块数据"
                    _sync_status["pct2"] = pct
            elif '概念' in line and ('K线' in line or '资金' in line):
                _sync_status["stage"] = "板块数据"
            elif 'Z哥信号' in line or '指标' in line or '计算' in line:
                _sync_status["stage"] = "Z哥指标计算"
                _sync_status["pct2"] = 100
            elif '股票列表' in line:
                _sync_status["stage"] = "股票列表更新"
        proc.wait()
        _sync_status["done"] = True
        _sync_status["stage"] = "完成"
    except Exception as e:
        _sync_status["log"].append(f"错误: {e}")
        _sync_status["done"] = True
        _sync_status["stage"] = "失败"
    finally:
        _sync_status["running"] = False


@app.post("/api/sync/start")
def sync_start():
    if _sync_status["running"]:
        return {"ok": False, "error": "同步已在运行中"}
    _th.Thread(target=_run_sync, daemon=True).start()
    return {"ok": True}


@app.get("/api/sync/status")
def sync_status():
    return {
        "running": _sync_status["running"],
        "stage": _sync_status["stage"],
        "log": _sync_status["log"],
        "done": _sync_status["done"],
    }


# ═══════════════════════════════════════════════════════════════════
# 健康检查
# ═══════════════════════════════════════════════════════════════════

@app.get("/api/health")
def health():
    return {
        "status": "ok",
        "llm_ready": config.llm_ready(),
        "feishu_ready": True,
    }
