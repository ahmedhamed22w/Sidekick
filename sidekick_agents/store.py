"""SQLite: the intervention log and pending proposals (they survive a restart)."""
from __future__ import annotations

import json
import sqlite3
import threading
import time
from dataclasses import asdict

from .messages import Contract


class Store:
    def __init__(self, path=":memory:"):
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.lock = threading.Lock()
        with self.lock:
            self.db.execute("create table if not exists log(ts real, agent text, event text, detail text)")
            self.db.execute("create table if not exists pending(id text primary key, body text)")
            self.db.execute("create table if not exists changes(ts real, contract text, requirement text, "
                            "requester integer, branch text, body text)")
            self.db.commit()

    def log(self, agent, event, detail=""):
        with self.lock:
            self.db.execute("insert into log values (?,?,?,?)", (time.time(), agent, event, detail))
            self.db.commit()

    def rows(self):
        with self.lock:
            return self.db.execute("select agent, event, detail from log order by ts").fetchall()

    def save_pending(self, c: Contract):
        with self.lock:
            self.db.execute("insert or replace into pending values (?,?)", (c.id, json.dumps(asdict(c))))
            self.db.commit()

    def drop_pending(self, pid):
        with self.lock:
            self.db.execute("delete from pending where id=?", (pid,))
            self.db.commit()

    def load_pending(self):
        with self.lock:
            rows = self.db.execute("select body from pending").fetchall()
        return {c.id: c for c in (Contract(**json.loads(b)) for (b,) in rows)}

    def save_change(self, contract_id, requirement, requester, branch, body: dict):
        """One documented record per published edit (also written into the branch)."""
        with self.lock:
            self.db.execute("insert into changes values (?,?,?,?,?,?)",
                            (time.time(), contract_id, requirement, requester, branch, json.dumps(body)))
            self.db.commit()

    def changes(self):
        with self.lock:
            rows = self.db.execute(
                "select contract, requirement, requester, branch, body from changes order by ts").fetchall()
        return [dict(contract=c, requirement=r, requester=u, branch=b, **json.loads(body))
                for c, r, u, b, body in rows]
