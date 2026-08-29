"""SQLite persistence for macro and watchlist intelligence."""

from __future__ import annotations

from datetime import datetime
import json
from pathlib import Path
import sqlite3


DB = Path(__file__).resolve().parent.parent / "data" / "market_data.sqlite"
MAX_WATCHLIST_SIZE = 10


class IntelligenceStore:
    def __init__(self, database: str | Path = DB):
        self.database = Path(database)
        self._init_tables()

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.database)
        connection.row_factory = sqlite3.Row
        return connection

    def _init_tables(self) -> None:
        self.database.parent.mkdir(parents=True, exist_ok=True)
        connection = self._connect()
        connection.executescript(
            """
            CREATE TABLE IF NOT EXISTS intelligence_watchlist (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                code TEXT NOT NULL UNIQUE,
                name TEXT NOT NULL,
                created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS intelligence_reports (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                kind TEXT NOT NULL,
                subject TEXT NOT NULL,
                content_hash TEXT NOT NULL,
                payload TEXT NOT NULL,
                status TEXT NOT NULL,
                created_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_intelligence_reports_latest
                ON intelligence_reports(kind, subject, id DESC);
            CREATE TABLE IF NOT EXISTS intelligence_news_items (
                fingerprint TEXT PRIMARY KEY,
                code TEXT NOT NULL DEFAULT '',
                title TEXT NOT NULL,
                summary TEXT NOT NULL DEFAULT '',
                source TEXT NOT NULL DEFAULT '',
                source_tier INTEGER NOT NULL DEFAULT 3,
                published_at TEXT NOT NULL DEFAULT '',
                url TEXT NOT NULL DEFAULT '',
                payload TEXT NOT NULL DEFAULT '{}',
                fetched_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS intelligence_source_health (
                source TEXT PRIMARY KEY,
                status TEXT NOT NULL,
                error TEXT NOT NULL DEFAULT '',
                last_success_at TEXT NOT NULL DEFAULT '',
                last_attempt_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS intelligence_update_runs (
                run_id TEXT PRIMARY KEY,
                status TEXT NOT NULL,
                stage TEXT NOT NULL,
                progress INTEGER NOT NULL,
                error TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            """
        )
        connection.commit()
        connection.close()

    def list_watchlist(self) -> list[dict]:
        connection = self._connect()
        rows = connection.execute(
            "SELECT code,name,created_at FROM intelligence_watchlist ORDER BY id"
        ).fetchall()
        connection.close()
        return [dict(row) for row in rows]

    def add_watch(self, code: str, name: str) -> dict:
        code = str(code).strip()
        name = str(name).strip() or code
        if not code:
            raise ValueError("股票代码不能为空")
        connection = self._connect()
        existing = connection.execute(
            "SELECT code FROM intelligence_watchlist WHERE code=?", (code,)
        ).fetchone()
        if existing:
            connection.execute(
                "UPDATE intelligence_watchlist SET name=? WHERE code=?", (name, code)
            )
        else:
            count = connection.execute(
                "SELECT COUNT(*) FROM intelligence_watchlist"
            ).fetchone()[0]
            if count >= MAX_WATCHLIST_SIZE:
                connection.close()
                raise ValueError("最多关注 10 只股票")
            connection.execute(
                "INSERT INTO intelligence_watchlist(code,name,created_at) VALUES (?,?,?)",
                (code, name, datetime.now().astimezone().isoformat()),
            )
        connection.commit()
        row = connection.execute(
            "SELECT code,name,created_at FROM intelligence_watchlist WHERE code=?", (code,)
        ).fetchone()
        connection.close()
        return dict(row)

    def remove_watch(self, code: str) -> None:
        connection = self._connect()
        connection.execute("DELETE FROM intelligence_watchlist WHERE code=?", (str(code),))
        connection.commit()
        connection.close()

    def create_update_run(self, run_id: str) -> dict:
        now = datetime.now().astimezone().isoformat()
        connection = self._connect()
        connection.execute(
            "INSERT INTO intelligence_update_runs(run_id,status,stage,progress,error,created_at,updated_at) "
            "VALUES (?,?,?,?,?,?,?)",
            (str(run_id), "queued", "等待开始", 0, "", now, now),
        )
        connection.commit()
        connection.close()
        return self.get_update_run(run_id)

    def update_run(
        self,
        run_id: str,
        *,
        status: str,
        stage: str,
        progress: int,
        error: str = "",
    ) -> dict:
        connection = self._connect()
        connection.execute(
            "UPDATE intelligence_update_runs SET status=?,stage=?,progress=?,error=?,updated_at=? "
            "WHERE run_id=?",
            (
                status, stage, max(0, min(100, int(progress))), str(error),
                datetime.now().astimezone().isoformat(), str(run_id),
            ),
        )
        connection.commit()
        connection.close()
        return self.get_update_run(run_id)

    def get_update_run(self, run_id: str) -> dict | None:
        connection = self._connect()
        row = connection.execute(
            "SELECT run_id,status,stage,progress,error,created_at,updated_at "
            "FROM intelligence_update_runs WHERE run_id=?", (str(run_id),)
        ).fetchone()
        connection.close()
        return dict(row) if row else None

    def get_latest_update_run(self) -> dict | None:
        connection = self._connect()
        row = connection.execute(
            "SELECT run_id,status,stage,progress,error,created_at,updated_at "
            "FROM intelligence_update_runs ORDER BY created_at DESC LIMIT 1"
        ).fetchone()
        connection.close()
        return dict(row) if row else None

    def save_report(
        self,
        kind: str,
        subject: str,
        content_hash: str,
        payload: dict,
        *,
        status: str,
    ) -> dict:
        created_at = datetime.now().astimezone().isoformat()
        connection = self._connect()
        cursor = connection.execute(
            "INSERT INTO intelligence_reports(kind,subject,content_hash,payload,status,created_at) "
            "VALUES (?,?,?,?,?,?)",
            (kind, subject, content_hash, json.dumps(payload, ensure_ascii=False), status, created_at),
        )
        connection.commit()
        report_id = cursor.lastrowid
        connection.close()
        return {"id": report_id, "created_at": created_at}

    def upsert_news(self, items: list[dict]) -> list[str]:
        connection = self._connect()
        inserted = []
        fetched_at = datetime.now().astimezone().isoformat()
        for item in items:
            exists = connection.execute(
                "SELECT 1 FROM intelligence_news_items WHERE fingerprint=?",
                (item["fingerprint"],),
            ).fetchone()
            connection.execute(
                "INSERT OR REPLACE INTO intelligence_news_items("
                "fingerprint,code,title,summary,source,source_tier,published_at,url,payload,fetched_at"
                ") VALUES (?,?,?,?,?,?,?,?,?,?)",
                (
                    item["fingerprint"], item.get("code", ""), item["title"],
                    item.get("summary", ""), item.get("source", ""),
                    item.get("source_tier", 3), item.get("published_at", ""),
                    item.get("url", ""), json.dumps(item, ensure_ascii=False), fetched_at,
                ),
            )
            if exists is None:
                inserted.append(item["fingerprint"])
        connection.commit()
        connection.close()
        return inserted

    def list_news(self, code: str, *, limit: int = 100, since: str = "") -> list[dict]:
        connection = self._connect()
        if since:
            rows = connection.execute(
                "SELECT payload FROM intelligence_news_items WHERE code=? AND published_at>=? "
                "ORDER BY published_at DESC,fetched_at DESC LIMIT ?",
                (str(code), str(since), int(limit)),
            ).fetchall()
        else:
            rows = connection.execute(
                "SELECT payload FROM intelligence_news_items WHERE code=? "
                "ORDER BY published_at DESC,fetched_at DESC LIMIT ?",
                (str(code), int(limit)),
            ).fetchall()
        connection.close()
        return [json.loads(row["payload"]) for row in rows]

    def get_latest_report(self, kind: str, subject: str) -> dict | None:
        connection = self._connect()
        row = connection.execute(
            "SELECT id,kind,subject,content_hash,payload,status,created_at "
            "FROM intelligence_reports WHERE kind=? AND subject=? ORDER BY id DESC LIMIT 1",
            (kind, subject),
        ).fetchone()
        connection.close()
        if row is None:
            return None
        result = dict(row)
        result["payload"] = json.loads(result["payload"])
        return result
