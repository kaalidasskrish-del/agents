"""Run history in SQLite, so runs and decisions survive a restart."""
import json
import sqlite3
from contextlib import closing
from pathlib import Path


def _connect(path: Path):
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path, timeout=10)
    db.execute("CREATE TABLE IF NOT EXISTS runs (id TEXT PRIMARY KEY, data TEXT NOT NULL)")
    return db


def save(path: Path, run: dict) -> None:
    with closing(_connect(path)) as db, db:
        db.execute("INSERT OR REPLACE INTO runs VALUES (?, ?)", (run["run_id"], json.dumps(run, default=str)))


def load(path: Path) -> dict:
    with closing(_connect(path)) as db:
        rows = db.execute("SELECT data FROM runs ORDER BY rowid").fetchall()
    return {r["run_id"]: r for r in (json.loads(row[0]) for row in rows)}
