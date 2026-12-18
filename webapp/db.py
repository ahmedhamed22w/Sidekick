"""Storage for the website: one database per project.

Postgres (set DATABASE_URL or POSTGRES_URL, e.g. Neon from the Vercel marketplace):
    every project gets its own schema  sk_<project id>  with its own tables.
SQLite (local, or Vercel without Postgres):
    every project gets its own file  <data dir>/project_<project id>.db.
On Vercel without Postgres the SQLite files live in /tmp and do not survive;
the site says so in its header ("storage: temporary").
"""
from __future__ import annotations

import json
import os
import re
import secrets
import sqlite3
import ssl
import threading
import time
from urllib.parse import unquote, urlparse

PROJECT_ID = re.compile(r"^[a-z0-9]{10}$")

PROJECT_TABLES = [
    "create table if not exists state (k text primary key, v text)",
    "create table if not exists messages (id text primary key, ts double precision, role text, "
    "author text, body text, buttons text, run text)",
    "create table if not exists runs (id text primary key, ts double precision, kind text, "
    "trace text, events text)",
]
INDEX_TABLE = ("create table if not exists sk_projects (id text primary key, ts double precision, "
               "name text, repo text, base text, mode text, telegram_chat text, owner text)")
PROJECT_FIELDS = ("id", "ts", "name", "repo", "base", "mode", "telegram_chat", "owner")


def new_id(n=10):
    alphabet = "abcdefghijklmnopqrstuvwxyz0123456789"
    return "".join(secrets.choice(alphabet) for _ in range(n))


def check_id(pid):
    if not isinstance(pid, str) or not PROJECT_ID.match(pid):
        raise KeyError("unknown project")
    return pid


class _Base:
    kind = "base"
    persistent = True

    # -- implemented by the backends --
    def _run(self, pid, sql, args=(), fetch=False):
        raise NotImplementedError

    def _create_project_db(self, pid):
        raise NotImplementedError

    def _drop_project_db(self, pid):
        raise NotImplementedError

    # -- index of projects --
    def create_project(self, name, repo, base, mode, telegram_chat, owner):
        pid = new_id()
        row = (pid, time.time(), name, repo, base, mode, telegram_chat, owner)
        self._run(None, "insert into sk_projects values (?,?,?,?,?,?,?,?)", row)
        self._create_project_db(pid)
        return dict(zip(PROJECT_FIELDS, row))

    def get_project(self, pid):
        rows = self._run(None, "select * from sk_projects where id=?", (check_id(pid),), fetch=True)
        if not rows:
            raise KeyError("unknown project")
        return dict(zip(PROJECT_FIELDS, rows[0]))

    def projects(self, ids):
        out = []
        for pid in ids:
            try:
                out.append(self.get_project(pid))
            except KeyError:
                pass
        return out

    def update_project(self, pid, **fields):
        allowed = {k: v for k, v in fields.items() if k in ("name", "mode", "telegram_chat", "base", "repo")}
        for k, v in allowed.items():
            self._run(None, f"update sk_projects set {k}=? where id=?", (v, check_id(pid)))
        return self.get_project(pid)

    def delete_project(self, pid):
        self._run(None, "delete from sk_projects where id=?", (check_id(pid),))
        self._drop_project_db(pid)

    # -- one project's own database --
    def load_state(self, pid):
        rows = self._run(pid, "select k, v from state", fetch=True)
        return {k: json.loads(v) for k, v in rows}

    def save_state(self, pid, state):
        for k, v in state.items():
            self._run(pid, "insert into state (k, v) values (?, ?) on conflict (k) do update set v = excluded.v",
                      (k, json.dumps(v)))

    def drop_state(self, pid, keys):
        for k in keys:
            self._run(pid, "delete from state where k=?", (k,))

    def add_message(self, pid, role, author, body, buttons=None, run=None):
        mid = new_id(12)
        ts = time.time()
        self._run(pid, "insert into messages values (?,?,?,?,?,?,?)",
                  (mid, ts, role, author, body, json.dumps(buttons or []), run))
        return {"id": mid, "ts": ts, "role": role, "author": author, "body": body,
                "buttons": buttons or [], "run": run}

    def messages(self, pid, limit=200):
        rows = self._run(pid, "select id, ts, role, author, body, buttons, run from messages "
                              "order by ts desc limit ?", (int(limit),), fetch=True)
        return [{"id": i, "ts": t, "role": r, "author": a, "body": b, "buttons": json.loads(bt or "[]"),
                 "run": run} for i, t, r, a, b, bt, run in reversed(rows)]

    def add_run(self, pid, kind, trace, events):
        rid = new_id(12)
        self._run(pid, "insert into runs values (?,?,?,?,?)",
                  (rid, time.time(), kind, json.dumps(trace), json.dumps(events)))
        return rid

    def runs(self, pid, limit=30):
        rows = self._run(pid, "select id, ts, kind, trace, events from runs order by ts desc limit ?",
                         (int(limit),), fetch=True)
        return [{"id": i, "ts": t, "kind": k, "trace": json.loads(tr), "events": json.loads(ev)}
                for i, t, k, tr, ev in rows]


class SQLiteDB(_Base):
    kind = "sqlite"

    def __init__(self, folder, persistent=True):
        self.folder = folder
        self.persistent = persistent
        os.makedirs(folder, exist_ok=True)
        self.lock = threading.Lock()
        self._run(None, INDEX_TABLE)

    def _path(self, pid):
        return os.path.join(self.folder, "index.db" if pid is None else f"project_{check_id(pid)}.db")

    def _run(self, pid, sql, args=(), fetch=False):
        with self.lock:
            con = sqlite3.connect(self._path(pid))
            try:
                cur = con.execute(sql, args)
                rows = cur.fetchall() if fetch else None
                con.commit()
                return rows
            finally:
                con.close()

    def _create_project_db(self, pid):
        for sql in PROJECT_TABLES:
            self._run(pid, sql)

    def _drop_project_db(self, pid):
        try:
            os.remove(self._path(pid))
        except FileNotFoundError:
            pass


class PostgresDB(_Base):
    kind = "postgres"

    def __init__(self, url):
        import pg8000.dbapi
        u = urlparse(url)
        self._connect = lambda: pg8000.dbapi.connect(
            user=unquote(u.username or ""), password=unquote(u.password or ""),
            host=u.hostname, port=u.port or 5432, database=(u.path or "/postgres")[1:] or "postgres",
            ssl_context=None if "sslmode=disable" in (u.query or "") else ssl.create_default_context(),
            timeout=20)
        self.lock = threading.Lock()
        self.con = None
        self._run(None, INDEX_TABLE)

    def _run(self, pid, sql, args=(), fetch=False):
        sql = sql.replace("?", "%s")
        with self.lock:
            for attempt in (1, 2):           # serverless: a kept connection may have gone stale
                try:
                    if self.con is None:
                        self.con = self._connect()
                    cur = self.con.cursor()
                    cur.execute(f"set search_path to {'sk_' + check_id(pid) if pid else 'public'}")
                    cur.execute(sql, args)
                    rows = cur.fetchall() if fetch else None
                    self.con.commit()
                    return rows
                except Exception:
                    try:
                        self.con.close()
                    except Exception:
                        pass
                    self.con = None
                    if attempt == 2:
                        raise

    def _create_project_db(self, pid):
        self._run(None, f"create schema if not exists sk_{check_id(pid)}")
        for sql in PROJECT_TABLES:
            self._run(pid, sql)

    def _drop_project_db(self, pid):
        self._run(None, f"drop schema if exists sk_{check_id(pid)} cascade")


_db = None


def get_db():
    global _db
    if _db is None:
        url = os.environ.get("DATABASE_URL") or os.environ.get("POSTGRES_URL")
        if url:
            _db = PostgresDB(url)
        elif os.environ.get("VERCEL"):
            _db = SQLiteDB("/tmp/sidekick-data", persistent=False)
        else:
            _db = SQLiteDB(os.environ.get("SIDEKICK_DATA", os.path.join(os.path.dirname(__file__), "..", "data")))
    return _db
