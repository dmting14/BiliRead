"""Bounded, expiring cache for completed transcripts; no media or signed URLs."""
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import time

TTL = 7 * 86400
CAPACITY = 16 * 1024 * 1024


def app_dir():
    base = Path(os.environ.get("LOCALAPPDATA", Path.home() / ".cache"))
    return base / "BiliRead"


def cache_dir():
    return Path(os.environ.get("BILIREAD_CACHE", app_dir() / "cache"))


def cache_key(*parts):
    return hashlib.sha256(json.dumps(parts, ensure_ascii=True).encode()).hexdigest()


def cache_access(key, value=None):
    root = cache_dir()
    root.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(root / "transcripts.sqlite3", timeout=3)
    try:
        with db:
            db.execute("CREATE TABLE IF NOT EXISTS entries (key TEXT PRIMARY KEY, saved REAL, body BLOB)")
            now = time.time()
            db.execute("DELETE FROM entries WHERE saved < ?", (now - TTL,))
            if value is None:
                row = db.execute("SELECT body FROM entries WHERE key=?", (key,)).fetchone()
                return json.loads(row[0]) if row else None
            body = json.dumps(value, ensure_ascii=False, allow_nan=False).encode("utf-8")
            if len(body) <= CAPACITY:
                db.execute("INSERT OR REPLACE INTO entries VALUES (?,?,?)", (key, now, body))
                sizes = db.execute("SELECT key,length(body) FROM entries ORDER BY saved DESC").fetchall()
                total = 0
                for old_key, size in sizes:
                    total += size
                    if total > CAPACITY:
                        db.execute("DELETE FROM entries WHERE key=?", (old_key,))
    finally:
        db.close()
