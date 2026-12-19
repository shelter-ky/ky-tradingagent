"""Local VCP alert ledger. First alerts and the day's transitions commit together."""
import json
import sqlite3
from contextlib import closing, contextmanager
from pathlib import Path


class AlertStore:
    def __init__(self, folder):
        folder = Path(folder)
        folder.mkdir(parents=True, exist_ok=True)
        self.path = folder / "提醒账本.sqlite3"
        with self.transaction() as db:
            db.execute("CREATE TABLE IF NOT EXISTS alerts (key TEXT PRIMARY KEY, payload TEXT NOT NULL)")
            db.execute("CREATE TABLE IF NOT EXISTS journals (day TEXT PRIMARY KEY, payload TEXT NOT NULL)")
            db.execute("CREATE TABLE IF NOT EXISTS migrations (name TEXT PRIMARY KEY)")
            if not db.execute("SELECT 1 FROM migrations WHERE name='legacy-json'").fetchone():
                path = folder / "前向观察.json"
                if path.is_file():
                    for key, event in json.loads(path.read_text(encoding="utf-8")).items():
                        self.put_event(db, key, event)
                for path in sorted(folder.glob("????-??-??提醒.json")):
                    journal = json.loads(path.read_text(encoding="utf-8"))
                    self.put_journal(db, path.name[:10], journal)
                db.execute("INSERT INTO migrations VALUES ('legacy-json')")

    @contextmanager
    def transaction(self):
        with closing(sqlite3.connect(self.path, timeout=5)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            yield db

    def book(self):
        with closing(sqlite3.connect(self.path)) as db:
            return {k: json.loads(v) for k,v in db.execute("SELECT key,payload FROM alerts")}

    def journal(self, day):
        with closing(sqlite3.connect(self.path)) as db:
            row = db.execute("SELECT payload FROM journals WHERE day=?", (day,)).fetchone()
        return json.loads(row[0]) if row else {}

    @staticmethod
    def put_event(db, key, event):
        db.execute("INSERT OR REPLACE INTO alerts VALUES (?,?)",
                   (key, json.dumps(event, ensure_ascii=False, allow_nan=False)))

    @staticmethod
    def put_journal(db, day, journal):
        db.execute("INSERT OR REPLACE INTO journals VALUES (?,?)",
                   (day, json.dumps(journal, ensure_ascii=False, allow_nan=False)))
