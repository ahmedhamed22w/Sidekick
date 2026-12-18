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
# Accounts and group chats (shared by every project, in the index database / public schema).
ACCOUNT_TABLES = [
    "create table if not exists sk_users (id text primary key, ts double precision, "
    "username text unique, name text, pw text)",
    "create table if not exists sk_sessions (token text primary key, user_id text, ts double precision, "
    "expires double precision)",
    "create table if not exists sk_members (project_id text, user_id text, role text, ts double precision, "
    "primary key (project_id, user_id))",
    "create table if not exists sk_invites (project_id text primary key, code text unique)",
]
USER_FIELDS = ("id", "ts", "username", "name")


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
        self._run(None, "delete from sk_members where project_id=?", (pid,))
        self._run(None, "delete from sk_invites where project_id=?", (pid,))
        self._drop_project_db(pid)

    # -- accounts --
    def _init_accounts(self):
        for sql in ACCOUNT_TABLES:
            self._run(None, sql)

    def create_user(self, username, name, pw):
        uid = str(secrets.randbelow(899_999_999) + 100_000_000)    # numeric: the agents use int ids
        row = (uid, time.time(), username, name, pw)
        self._run(None, "insert into sk_users values (?,?,?,?,?)", row)
        return dict(zip(USER_FIELDS, row[:4]))

    def user_by_name(self, username):
        rows = self._run(None, "select id, ts, username, name, pw from sk_users where username=?",
                         (username,), fetch=True)
        return ({**dict(zip(USER_FIELDS, rows[0][:4])), "pw": rows[0][4]}) if rows else None

    def user(self, uid):
        rows = self._run(None, "select id, ts, username, name from sk_users where id=?", (str(uid),), fetch=True)
        return dict(zip(USER_FIELDS, rows[0])) if rows else None

    def add_session(self, token_hash, uid, expires):
        self._run(None, "delete from sk_sessions where expires < ?", (time.time(),))
        self._run(None, "insert into sk_sessions values (?,?,?,?)", (token_hash, str(uid), time.time(), expires))

    def session_user(self, token_hash):
        rows = self._run(None, "select user_id, expires from sk_sessions where token=?", (token_hash,), fetch=True)
        if not rows or rows[0][1] < time.time():
            return None
        return self.user(rows[0][0])

    def drop_session(self, token_hash):
        self._run(None, "delete from sk_sessions where token=?", (token_hash,))

    # -- group chats --
    def add_member(self, pid, uid, role="member"):
        self._run(None, "insert into sk_members values (?,?,?,?) on conflict (project_id, user_id) do nothing",
                  (check_id(pid), str(uid), role, time.time()))

    def remove_member(self, pid, uid):
        self._run(None, "delete from sk_members where project_id=? and user_id=?", (check_id(pid), str(uid)))

    def role(self, pid, uid):
        rows = self._run(None, "select role from sk_members where project_id=? and user_id=?",
                         (check_id(pid), str(uid)), fetch=True)
        return rows[0][0] if rows else None

    def members(self, pid):
        rows = self._run(None, "select u.id, u.username, u.name, m.role, m.ts from sk_members m "
                               "join sk_users u on u.id = m.user_id where m.project_id=? order by m.ts",
                         (check_id(pid),), fetch=True)
        return [{"id": i, "username": un, "name": n, "role": r, "since": t} for i, un, n, r, t in rows]

    def member_count(self, pid):
        return self._run(None, "select count(*) from sk_members where project_id=?", (check_id(pid),),
                         fetch=True)[0][0]

    def user_projects(self, uid):
        rows = self._run(None, "select p.id, m.role from sk_projects p join sk_members m on m.project_id = p.id "
                               "where m.user_id=? order by p.ts desc", (str(uid),), fetch=True)
        out = []
        for pid, role in rows:
            p = self.get_project(pid)
            p.update(role=role, members=self.member_count(pid))
            out.append(p)
        return out

    def set_invite(self, pid, code):
        self._run(None, "insert into sk_invites values (?, ?) on conflict (project_id) do update set code = excluded.code",
                  (check_id(pid), code))

    def invite(self, pid):
        rows = self._run(None, "select code from sk_invites where project_id=?", (check_id(pid),), fetch=True)
        return rows[0][0] if rows else None

    def project_by_invite(self, code):
        rows = self._run(None, "select project_id from sk_invites where code=?", (code,), fetch=True)
        return rows[0][0] if rows else None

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

    def messages(self, pid, limit=200, after=0.0):
        rows = self._run(pid, "select id, ts, role, author, body, buttons, run from messages where ts > ? "
                              "order by ts desc limit ?", (float(after), int(limit)), fetch=True)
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
        self._init_accounts()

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
        self._init_accounts()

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
