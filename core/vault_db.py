"""Owner-only incremental storage. Legacy JSON is a read-only migration source."""
from contextlib import closing
import json
import os
import sqlite3


class VaultDB:
    def __init__(self, path):
        self.path = path
        self.previous = {}
        self.order = {}

    def connect(self):
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        fd = os.open(self.path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        try:
            os.fchmod(fd, 0o600)
        finally:
            os.close(fd)
        return sqlite3.connect(self.path)

    def load(self):
        with closing(self.connect()) as db, db:
            db.execute("CREATE TABLE IF NOT EXISTS items (kind TEXT, id TEXT, data TEXT, PRIMARY KEY(kind,id))")
            db.execute("CREATE TABLE IF NOT EXISTS ordering (kind TEXT PRIMARY KEY, ids TEXT)")
            self.order = {k: json.loads(v) for k, v in db.execute("SELECT kind,ids FROM ordering")}
            if not self.order:
                return None
            self.previous = {(k, i): json.loads(v) for k, i, v in db.execute("SELECT kind,id,data FROM items")}
            return {
                k: [self.previous[k, i] for i in ids if (k, i) in self.previous]
                for k, ids in self.order.items()
                if isinstance(ids, list)
            }

    def write(self, payload):
        groups = ("history", "snippets")
        current = {(k, row["id"]): row for k in groups for row in payload[k]}
        order = {k: [row["id"] for row in payload[k]] for k in groups}
        try:
            with closing(self.connect()) as db, db:
                db.executemany("DELETE FROM items WHERE kind=? AND id=?", self.previous.keys() - current.keys())
                db.executemany("INSERT OR REPLACE INTO items VALUES (?,?,?)", (
                    (*key, json.dumps(row, ensure_ascii=False))
                    for key, row in current.items() if self.previous.get(key) != row))
                db.executemany("INSERT OR REPLACE INTO ordering VALUES (?,?)", (
                    (k, json.dumps(ids)) for k, ids in order.items() if self.order.get(k) != ids))
        except sqlite3.Error as exc:
            raise OSError("Vault database write failed") from exc
        self.previous, self.order = current, order
