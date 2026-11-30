"""Background synchronization for the dashboard's SQLite market cache."""

from datetime import date, datetime, timezone
from pathlib import Path
import re
import sqlite3
import subprocess
import sys
from threading import Lock, Thread

ROOT = Path(__file__).resolve().parents[1]
_start_lock = Lock()

_sync_status = {"running": False, "stage": "", "log": [], "done": False, "pct1": 0, "pct2": 0, "last_success_at": None, "reason": None}

def _run_sync(intelligence_service):
    try:
        # 智能检测需要补多少天
        db = str(ROOT / "data" / "market_data.sqlite")
        conn = sqlite3.connect(db)
        latest = conn.execute("SELECT MAX(date) FROM daily_k WHERE CAST(SUBSTR(date,1,4) AS INTEGER) < 2030").fetchone()[0] or "2000-01-01"
        conn.close()
        gap = (date.today() - date.fromisoformat(latest)).days if latest else 365
        days = max(1, min(gap + 3, 365))  # 至少1天，最多365天，加3天缓冲
        _sync_status["log"].append(f"最新数据: {latest}，需补 {days} 天")
        _sync_status["pct1"] = 2
        _sync_status["stage"] = "连接数据源…"
        proc = subprocess.Popen(
            [sys.executable, "-B", "-u", str(ROOT / "scripts" / "sync_daily.py"), "--days", str(days)],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, bufsize=1,
            cwd=str(ROOT)
        )
        # 步骤权重（总100%），用于合成单一总进度条
        _W = {"KLINE": 38, "INDEX": 2, "STOCK": 3, "CONCEPT": 15, "FUND": 2, "SIGNAL": 40}
        _ORDER = ["KLINE", "INDEX", "STOCK", "CONCEPT", "FUND", "SIGNAL"]
        def _overall(step, pct):
            total = 0
            for s in _ORDER:
                if s == step:
                    total += _W[s] * pct / 100
                    break
                else:
                    total += _W[s]
            return int(total)
        for line in iter(proc.stdout.readline, ''):
            line = line.strip()
            if not line: continue
            _sync_status["log"].append(line)
            if len(_sync_status["log"]) > 100: _sync_status["log"] = _sync_status["log"][-100:]
            # Parse progress: "[KLINE:200/7368] 3%" / "[CONCEPT:50/400] 12%" / "[SIGNAL:500/5000] 10%"
            m = re.search(r'\[(KLINE|CONCEPT|SIGNAL):(\d+)/(\d+)\]\s*(\d+)%', line)
            if m:
                step, pct = m.group(1), int(m.group(4))
                _sync_status["pct1"] = _overall(step, pct)
                if step == "KLINE":
                    _sync_status["stage"] = f"个股/指数K线 {pct}%"
                elif step == "CONCEPT":
                    _sync_status["stage"] = f"板块数据 {pct}%"
                elif step == "SIGNAL":
                    _sync_status["stage"] = f"Z哥指标计算 {pct}%"
            elif '指数 K 线' in line:
                _sync_status["pct1"] = _W["KLINE"]
                _sync_status["stage"] = "指数K线"
            elif '股票列表' in line:
                _sync_status["pct1"] = _W["KLINE"] + _W["INDEX"]
                _sync_status["stage"] = "股票列表"
            elif '概念 K 线' in line:
                _sync_status["pct1"] = _W["KLINE"] + _W["INDEX"] + _W["STOCK"]
                _sync_status["stage"] = "板块数据"
            elif '概念资金' in line:
                _sync_status["pct1"] = sum(_W[s] for s in _ORDER[:4])
                _sync_status["stage"] = "概念资金流"
            elif 'Z哥信号' in line:
                _sync_status["pct1"] = sum(_W[s] for s in _ORDER[:5])
                _sync_status["stage"] = "Z哥指标计算"
        proc.wait()
        if proc.returncode:
            raise RuntimeError(f"行情数据同步失败（退出码 {proc.returncode}）")
        _sync_status["last_success_at"] = datetime.now(timezone.utc).isoformat()
        _sync_status["pct1"] = 96
        _sync_status["stage"] = "更新宏观与特别关注情报"
        _sync_status["log"].append("开始更新宏观数据、政策新闻与特别关注股票新闻")
        try:
            intelligence_run = intelligence_service.queue_refresh()
            intelligence_service.run_refresh(intelligence_run["run_id"])
            _sync_status["log"].append("信息情报更新完成")
        except Exception as intelligence_error:
            _sync_status["log"].append(f"信息情报更新失败，行情数据已正常完成: {intelligence_error}")
        _sync_status["done"] = True
        _sync_status["stage"] = "完成"
        _sync_status["pct1"] = 100
    except Exception as e:
        _sync_status["log"].append(f"错误: {e}")
        _sync_status["done"] = True
        _sync_status["stage"] = "失败"
        _sync_status["reason"] = str(e) if isinstance(e, RuntimeError) else type(e).__name__
    finally:
        _sync_status["running"] = False


def start(intelligence_service):
    with _start_lock:
        if _sync_status["running"]:
            return {"ok": False, "error": "同步已在运行中"}
        _sync_status.update(running=True, stage="启动中…", log=[], done=False, pct1=0, pct2=0, reason=None)
        try:
            Thread(target=_run_sync, args=(intelligence_service,), daemon=True).start()
        except RuntimeError:
            _sync_status.update(running=False, stage="失败", done=True, reason="无法启动同步")
            return {"ok": False, "error": _sync_status["reason"]}
    return {"ok": True}


def status():
    return {**_sync_status, "log": list(_sync_status["log"])}
