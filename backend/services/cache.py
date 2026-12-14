import json
import os
import sqlite3
from contextlib import closing
from datetime import datetime, timezone, timedelta

from backend.config import ROOT


def now():
    return datetime.now(timezone.utc)


class Cache:
    def __init__(self, path=ROOT / "backend" / "discovery.sqlite3", ttl=None):
        self.path = path
        self.ttl = int(os.getenv("RADAR_TTL_SECONDS", "21600")) if ttl is None else ttl
        with closing(sqlite3.connect(path)) as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("""CREATE TABLE IF NOT EXISTS cache(
                kind TEXT, key TEXT, retrieved TEXT NOT NULL, payload TEXT NOT NULL,
                PRIMARY KEY(kind,key))""")

    def get(self, kind, key):
        with closing(sqlite3.connect(self.path)) as db:
            row = db.execute("SELECT retrieved,payload FROM cache WHERE kind=? AND key=?",
                             (kind, key)).fetchone()
        if row:
            try:
                stamp = datetime.fromisoformat(row[0])
                ttl = min(self.ttl, 600) if kind.startswith("missing:") else self.ttl
                if 0 <= (now() - stamp).total_seconds() < ttl:
                    return stamp, json.loads(row[1])
            except (ValueError, TypeError):
                pass
        return None

    def recent_events(self):
        """Reuse extracted public events across profiles, never raw search snippets."""
        cutoff = (now() - timedelta(seconds=self.ttl)).isoformat()
        with closing(sqlite3.connect(self.path)) as db:
            for (payload,) in db.execute(
                    "SELECT payload FROM cache WHERE kind='request' AND retrieved>=?", (cutoff,)):
                try:
                    data = json.loads(payload)
                    for group in ("events", "excluded"):
                        yield from data.get(group, [])
                except (ValueError, TypeError, AttributeError):
                    continue

    def put(self, kind, key, data, stamp=None):
        stamp = stamp or now()
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("INSERT OR REPLACE INTO cache VALUES(?,?,?,?)",
                       (kind, key, stamp.isoformat(), json.dumps(data, ensure_ascii=False)))
        return stamp
