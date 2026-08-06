"""SQLite persistence for research jobs, reports, and lifecycle state."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from datetime import datetime
from pathlib import Path

from core.research_models import ResearchJob, ResearchReport


class ResearchStore:
    def __init__(self, db_path: str | Path):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.init_tables()

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(str(self.db_path))
        connection.row_factory = sqlite3.Row
        return connection

    def init_tables(self) -> None:
        with closing(self._connect()) as connection:
            connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS research_reports (
                  report_id TEXT PRIMARY KEY,
                  code TEXT NOT NULL,
                  version INTEGER NOT NULL,
                  generated_at TEXT NOT NULL,
                  status TEXT NOT NULL,
                  expires_short TEXT NOT NULL,
                  expires_medium TEXT NOT NULL,
                  expires_long TEXT NOT NULL,
                  report_json TEXT NOT NULL,
                  invalidation_reason TEXT DEFAULT ''
                );
                CREATE INDEX IF NOT EXISTS idx_research_reports_code_version
                ON research_reports(code, version DESC);

                CREATE TABLE IF NOT EXISTS research_jobs (
                  job_id TEXT PRIMARY KEY,
                  code TEXT NOT NULL,
                  status TEXT NOT NULL,
                  stage TEXT NOT NULL,
                  progress INTEGER NOT NULL,
                  report_id TEXT DEFAULT '',
                  error TEXT DEFAULT '',
                  created_at TEXT NOT NULL,
                  updated_at TEXT NOT NULL
                );
                """
            )
            connection.commit()

    def save_report(self, report: ResearchReport) -> int:
        with closing(self._connect()) as connection:
            row = connection.execute(
                "SELECT COALESCE(MAX(version), 0) AS version "
                "FROM research_reports WHERE code = ?",
                (report.code,),
            ).fetchone()
            version = int(row["version"]) + 1
            connection.execute(
                """
                INSERT INTO research_reports (
                    report_id, code, version, generated_at, status,
                    expires_short, expires_medium, expires_long,
                    report_json, invalidation_reason
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    report.report_id,
                    report.code,
                    version,
                    report.generated_at.isoformat(),
                    report.status,
                    report.expires_at["short"].isoformat(),
                    report.expires_at["medium"].isoformat(),
                    report.expires_at["long"].isoformat(),
                    report.model_dump_json(),
                    report.invalidation_reason,
                ),
            )
            connection.commit()
        return version

    @staticmethod
    def _report_from_row(row: sqlite3.Row | None) -> ResearchReport | None:
        if row is None:
            return None
        report = ResearchReport.model_validate_json(row["report_json"])
        return report.model_copy(
            update={
                "status": row["status"],
                "invalidation_reason": row["invalidation_reason"] or "",
            }
        )

    def get_report(self, report_id: str) -> ResearchReport | None:
        with closing(self._connect()) as connection:
            row = connection.execute(
                "SELECT * FROM research_reports WHERE report_id = ?",
                (report_id,),
            ).fetchone()
        return self._report_from_row(row)

    def get_current_report(self, code: str) -> ResearchReport | None:
        with closing(self._connect()) as connection:
            row = connection.execute(
                "SELECT * FROM research_reports "
                "WHERE code = ? AND status = 'valid' "
                "ORDER BY version DESC LIMIT 1",
                (code,),
            ).fetchone()
        return self._report_from_row(row)

    def list_history(self, code: str) -> list[dict]:
        with closing(self._connect()) as connection:
            rows = connection.execute(
                "SELECT report_id, version, generated_at, status, "
                "expires_short, expires_medium, expires_long, invalidation_reason "
                "FROM research_reports WHERE code = ? ORDER BY version DESC",
                (code,),
            ).fetchall()
        return [dict(row) for row in rows]

    def set_report_status(self, report_id: str, status: str, reason: str = "") -> None:
        if status not in {"valid", "blocked", "expired", "invalidated"}:
            raise ValueError("unsupported research report status")
        with closing(self._connect()) as connection:
            connection.execute(
                "UPDATE research_reports SET status = ?, invalidation_reason = ? "
                "WHERE report_id = ?",
                (status, reason, report_id),
            )
            connection.commit()

    def invalidate(self, report_id: str, reason: str) -> None:
        self.set_report_status(report_id, "invalidated", reason)

    def save_job(self, job: ResearchJob) -> None:
        with closing(self._connect()) as connection:
            connection.execute(
                """
                INSERT INTO research_jobs (
                    job_id, code, status, stage, progress, report_id,
                    error, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(job_id) DO UPDATE SET
                    status=excluded.status,
                    stage=excluded.stage,
                    progress=excluded.progress,
                    report_id=excluded.report_id,
                    error=excluded.error,
                    updated_at=excluded.updated_at
                """,
                (
                    job.job_id,
                    job.code,
                    job.status,
                    job.stage,
                    job.progress,
                    job.report_id,
                    job.error,
                    job.created_at.isoformat(),
                    job.updated_at.isoformat(),
                ),
            )
            connection.commit()

    def get_job(self, job_id: str) -> ResearchJob | None:
        with closing(self._connect()) as connection:
            row = connection.execute(
                "SELECT * FROM research_jobs WHERE job_id = ?",
                (job_id,),
            ).fetchone()
        if row is None:
            return None
        return ResearchJob(
            job_id=row["job_id"],
            code=row["code"],
            status=row["status"],
            stage=row["stage"],
            progress=row["progress"],
            report_id=row["report_id"],
            error=row["error"],
            created_at=datetime.fromisoformat(row["created_at"]),
            updated_at=datetime.fromisoformat(row["updated_at"]),
        )


def evaluate_lifecycle(
    report: ResearchReport,
    current_price: float,
    latest_financial_as_of: str,
    has_major_event: bool,
    zg_reversed: bool,
) -> tuple[str, str]:
    if has_major_event:
        return "invalidated", "发生重大事件"
    if latest_financial_as_of and latest_financial_as_of > report.financial_as_of:
        return "invalidated", "新财报发布"
    if zg_reversed:
        return "invalidated", "Z哥关键趋势信号反转"

    rules = [
        rule
        for decision in report.horizons.values()
        for action in decision.personalized_trade_plan + decision.general_trade_plan
        for rule in action.invalidation_conditions
    ]
    for rule in rules:
        if (
            rule.kind == "price_below"
            and rule.threshold is not None
            and current_price < rule.threshold
        ):
            return "invalidated", rule.description
        if (
            rule.kind == "price_above"
            and rule.threshold is not None
            and current_price > rule.threshold
        ):
            return "invalidated", rule.description

    if all(
        expires_at <= datetime.now(expires_at.tzinfo)
        for expires_at in report.expires_at.values()
    ):
        return "expired", "所有周期建议均已过期"
    return report.status, report.invalidation_reason
