"""Create a consistent local SQLite backup and verify a restored copy."""

import argparse
from contextlib import closing
from datetime import datetime, timezone
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory


ROOT = Path(__file__).resolve().parents[1]
DATABASE = ROOT / "data/long_term_investing.sqlite"
BACKUPS = ROOT / "data/system_optimization/recovery"
QUERIES = {
    "snapshots": "SELECT COUNT(*), MAX(day), SUM(reserve) FROM snapshots",
    "cashflows": "SELECT kind, COUNT(*), SUM(amount) FROM cashflows GROUP BY kind",
    "plans": "SELECT COUNT(*) FROM manager_plans",
    "fills": "SELECT COUNT(*), SUM(amount) FROM manager_fills",
}


def readonly(path):
    return closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True))


def verify_database(path):
    with readonly(path) as connection:
        if connection.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
            raise ValueError("组合账本完整性检查失败")
        return {name: connection.execute(statement).fetchall() for name, statement in QUERIES.items()}


def backup(source, destination):
    if not source.is_file():
        raise FileNotFoundError(source)
    now = datetime.now(timezone.utc)
    folder = destination / now.strftime("%Y%m%dT%H%M%S%fZ")
    folder.mkdir(parents=True, exist_ok=False)
    name = "long_term_investing.sqlite"
    path = folder / name
    with readonly(source) as connection, closing(sqlite3.connect(path)) as target:
        connection.backup(target)
    expected = verify_database(path)
    with TemporaryDirectory(prefix="restore-finance-ledger-") as temporary:
        restored = Path(temporary) / name
        with readonly(path) as connection, closing(sqlite3.connect(restored)) as target:
            connection.backup(target)
        if verify_database(restored) != expected:
            raise ValueError("独立恢复后快照、流水、计划或成交合计不一致")
    record = {"file": name, "created_at": now.isoformat(), "sha256": sha256(path.read_bytes()).hexdigest(),
              "integrity": "ok", "restore": "verified"}
    (folder / "backup.json").write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")
    return folder


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, default=DATABASE)
    parser.add_argument("--destination", type=Path, default=BACKUPS)
    args = parser.parse_args()
    print(backup(args.source, args.destination))
