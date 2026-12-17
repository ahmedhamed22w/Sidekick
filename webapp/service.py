"""Runs the same four-agent Sidekick for one project and one request.

A web server may forget everything between requests, so each request:
  1. loads the project's memory from its own database,
  2. rebuilds Sidekick (Monitor, Communication, Helper, Verifier, unchanged),
  3. delivers the person's message through the bus and pumps it,
  4. saves the memory again, with the replies and the agent trace (the workflow).
"""
from __future__ import annotations

import os
import re
import time
from collections import deque
from dataclasses import asdict

from sidekick_agents import Sidekick
from sidekick_agents.messages import Contract, ReqState
from sidekick_agents.store import Store

from .db import get_db

REPO_NAME = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
TZ_NAME = re.compile(r"^[A-Za-z_]+(/[A-Za-z0-9_+-]+){0,2}$")
REMINDER_HOURS = float(os.environ.get("REMINDER_HOURS", "4") or 0)


class UserError(Exception):
    """A problem the person can fix (bad repo name, unknown project...)."""


def parse_repo(text):
    t = (text or "").strip()
    t = re.sub(r"^(https?://)?(www\.)?github\.com/", "", t, flags=re.I)
    t = t.removesuffix("/").removesuffix(".git")
    t = "/".join(t.split("/")[:2])
    if not REPO_NAME.match(t):
        raise UserError("Give the repository as owner/name or a github.com link.")
    return t


class WebNotifier:
    """Collects what the Communication agent says; optionally mirrors it to Telegram."""

    def __init__(self, telegram=None):
        self.sent = []
        self.telegram = telegram
        self.telegram_error = None

    def send(self, text, buttons=None):
        self.sent.append((text, list(buttons or [])))
        self.mirror(text + ("\n\n(Confirm or reject this on the Sidekick website.)" if buttons else ""))

    def mirror(self, text):
        if self.telegram is None:
            return
        try:
            self.telegram.send(text)
        except Exception as e:          # the website keeps working when Telegram does not
            self.telegram_error = f"{type(e).__name__}"


def telegram_for(project):
    token = os.environ.get("TELEGRAM_TOKEN", "").strip()
    chat = (project.get("telegram_chat") or "").strip()
    if not token or not chat:
        return None
    from sidekick_agents.notifier import TelegramNotifier
    return TelegramNotifier(token, chat)


def make_repo(project):
    from sidekick_agents.repo import GitHubRepo
    try:
        return GitHubRepo(os.environ.get("GITHUB_TOKEN", "").strip() or None,
                          project["repo"], project.get("base") or None)
    except Exception as e:
        status = getattr(e, "status", None)
        if status == 404:
            raise UserError(f"GitHub cannot find {project['repo']} (or the server's token cannot see it).")
        if status in (401, 403):
            raise UserError("GitHub refused the request (token missing, wrong, or rate limited).")
        raise UserError(f"Could not open {project['repo']} on GitHub: {type(e).__name__}")


def make_llm(project):
    key = os.environ.get("GROQ_API_KEY", "").strip()
    if project["mode"] != "assisted" or not key:
        return None
    from sidekick_agents.llm import GroqLLM
    return GroqLLM(key, os.environ.get("GROQ_MODEL", "openai/gpt-oss-20b"))


# ---- memory: what one project remembers between requests ---------------------
def _restore_store(state):
    store = Store()
    for body in state.get("pending", []):
        store.save_pending(Contract(**body))
    with store.lock:
        for row in state.get("changes", []):
            store.db.execute("insert into changes values (?,?,?,?,?,?)", tuple(row))
        store.db.commit()
    return store


def _dump_store(store):
    with store.lock:
        changes = store.db.execute("select * from changes order by ts").fetchall()
    return [asdict(c) for c in store.load_pending().values()], [list(r) for r in changes]


def _restore(sk, state):
    sk.monitor.last = dict(state.get("monitor_last", {}))
    comm = sk.comm
    comm.states = {d["id"]: ReqState(**d) for d in state.get("states", [])}
    comm.warnings = list(state.get("warnings", []))
    sig = state.get("last_signature")
    if sig:
        comm.last_signature = (tuple(tuple(x) for x in sig[0]), tuple(sig[1]))
    comm.last_report_at = state.get("last_report_at")
    comm.history = deque((tuple(x) for x in state.get("history", [])), maxlen=comm.history.maxlen)


def _snapshot(sk):
    comm = sk.comm
    pending, changes = _dump_store(sk.store)
    sig = comm.last_signature
    return {
        "monitor_last": sk.monitor.last,
        "states": [asdict(s) for s in comm.states.values()],
        "warnings": comm.warnings,
        "last_signature": [list(map(list, sig[0])), list(sig[1])] if sig else None,
        "last_report_at": comm.last_report_at,
        "history": [list(x) for x in comm.history],
        "pending": pending,
        "changes": changes,
    }


def _set_timezone(tz):
    if tz and TZ_NAME.match(tz) and hasattr(time, "tzset"):
        os.environ["TZ"] = tz
        time.tzset()


# ---- public API ----------------------------------------------------------------
def create_project(repo, name="", base="", mode="warn_only", telegram_chat="", owner=""):
    full = parse_repo(repo)
    mode = mode if mode in ("warn_only", "assisted") else "warn_only"
    telegram_chat = (telegram_chat or "").strip()
    if telegram_chat and not re.match(r"^-?\d{3,20}$|^@[A-Za-z0-9_]{4,40}$", telegram_chat):
        raise UserError("The Telegram chat id is a number like -1001234567890 (or @channelname).")
    return get_db().create_project(name.strip()[:60] or full, full, (base or "").strip()[:100], mode,
                                   telegram_chat, str(owner)[:40])


def run(project_id, kind, user_id=0, name="", text="", data="", tz=""):
    """kind: open | status | say | decide. Returns the new messages, the agent trace and the status."""
    db = get_db()
    project = db.get_project(project_id)
    _set_timezone(tz)
    state = db.load_state(project_id)
    notifier = WebNotifier(telegram_for(project))
    llm = make_llm(project)
    sk = Sidekick(make_repo(project), notifier, llm, mode=project["mode"], approvers=(),
                  store=_restore_store(state), reminder_hours=REMINDER_HOURS)
    _restore(sk, state)

    new = []
    user_id = int(user_id or 0)
    text = (text or "").strip()[:2000]
    if kind == "say":
        if not text:
            raise UserError("Type a message first.")
        new.append(db.add_message(project_id, "user", name or "You", text))
        notifier.mirror(f"{name or 'Someone'} (on the website): {text}")
    seen = len(sk.store.rows())
    started = time.time()
    if kind == "open":
        sk.tick(force=not state.get("states"))      # first visit: full report; later: reminders only
    elif kind == "status" or (kind == "say" and text.lower() in ("/status", "status", "/gaps")):
        sk.tick(force=True)
    elif kind == "say":
        sk.handle_text(text.removeprefix("/"), user_id, name)
    elif kind == "decide":
        sk.handle_callback(data, user_id)
    else:
        raise UserError("Unknown action.")

    trace = [{"from": "you" if s == "system" else s, "to": t, "type": m} for s, t, m in sk.bus.trace]
    events = [{"agent": a, "event": e, "detail": (d or "")[:400]} for a, e, d in sk.store.rows()[seen:]]
    rid = db.add_run(project_id, kind, trace, events) if trace else None
    for out, buttons in notifier.sent:
        new.append(db.add_message(project_id, "bot", "Sidekick", out, [list(b) for b in buttons], rid))
    db.save_state(project_id, _snapshot(sk))
    return {
        "messages": new,
        "run": {"id": rid, "kind": kind, "trace": trace, "events": events,
                "seconds": round(time.time() - started, 2),
                "errors": [f"{a}: {e[:200]}" for a, e in sk.bus.errors]},
        "status": status_view(sk),
        "telegram_error": notifier.telegram_error,
    }


def status_view(sk):
    comm = sk.comm
    return {
        "requirements": [asdict(s) for s in comm.states.values()],
        "warnings": list(comm.warnings),
        "pending": [{"id": c.id, "requirement": c.requirement, "files": c.files, "requester": c.requester}
                    for c in comm.pending.values()],
        "agents": sorted(sk.bus.agents),
        "model": getattr(sk.voice.llm, "model", None) if sk.voice and sk.voice.llm else None,
        "last_report_at": comm.last_report_at,
    }


def history(project_id):
    db = get_db()
    project = db.get_project(project_id)
    state = db.load_state(project_id)
    return {"project": project, "messages": db.messages(project_id), "runs": db.runs(project_id, 15),
            "status": {"requirements": state.get("states", []), "warnings": state.get("warnings", []),
                       "pending": [{"id": c["id"], "requirement": c["requirement"], "files": c["files"],
                                    "requester": c["requester"]} for c in state.get("pending", [])],
                       "last_report_at": state.get("last_report_at")}}


def config():
    db = get_db()
    return {"storage": db.kind, "persistent": db.persistent,
            "groq": bool(os.environ.get("GROQ_API_KEY")),
            "model": os.environ.get("GROQ_MODEL", "openai/gpt-oss-20b"),
            "github_token": bool(os.environ.get("GITHUB_TOKEN")),
            "telegram": bool(os.environ.get("TELEGRAM_TOKEN")),
            "telegram_bot": telegram_bot_name(),
            "access_code": bool(os.environ.get("SIDEKICK_ACCESS_CODE")),
            "reminder_hours": REMINDER_HOURS}


_bot_name = None


def telegram_bot_name():
    global _bot_name
    token = os.environ.get("TELEGRAM_TOKEN", "").strip()
    if not token or _bot_name is not None:
        return _bot_name or None
    import json
    import urllib.request
    try:
        with urllib.request.urlopen(f"https://api.telegram.org/bot{token}/getMe", timeout=5) as r:
            _bot_name = json.loads(r.read())["result"].get("username", "")
    except Exception:
        _bot_name = ""
    return _bot_name or None


__all__ = ["UserError", "create_project", "run", "history", "config", "parse_repo"]
