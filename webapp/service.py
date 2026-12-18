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
from sidekick_agents.communication import gap_text
from sidekick_agents.intent import route
from sidekick_agents.messages import Contract, ReqState
from sidekick_agents.store import Store

from .db import get_db

REPO_NAME = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
TZ_NAME = re.compile(r"^[A-Za-z_]+(/[A-Za-z0-9_+-]+){0,2}$")
REMINDER_HOURS = float(os.environ.get("REMINDER_HOURS", "4") or 0)
MAX_REPOS = 5
STATE_KEYS = ("monitor_last", "states", "warnings", "last_signature", "last_report_at", "history",
              "pending", "changes")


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


def parse_repos(value):
    """One chat can watch several repositories: a list, or text separated by commas,
    spaces or new lines. Duplicates are dropped; at most MAX_REPOS."""
    items = value if isinstance(value, (list, tuple)) else re.split(r"[\s,;]+", str(value or ""))
    out = []
    for item in items:
        if str(item).strip():
            full = parse_repo(str(item))
            if full.lower() not in (r.lower() for r in out):
                out.append(full)
    if not out:
        raise UserError("Add at least one GitHub repository (owner/name or a github.com link).")
    if len(out) > MAX_REPOS:
        raise UserError(f"One chat can watch up to {MAX_REPOS} repositories.")
    return out


def project_repos(project):
    return [r for r in (project.get("repo") or "").split(",") if r]


class WebNotifier:
    """Collects what the Communication agent says; optionally mirrors it to Telegram."""

    def __init__(self, telegram=None):
        self.sent = []
        self.telegram = telegram
        self.telegram_error = None

    def for_repo(self, label):
        return _RepoNotifier(self, label)

    def send(self, text, buttons=None, label=""):
        self.sent.append((text, list(buttons or []), label))
        self.mirror((f"[{label}] " if label else "") + text + ("\n\n(Confirm or reject this on the Sidekick website.)" if buttons else ""))

    def mirror(self, text):
        if self.telegram is None:
            return
        try:
            self.telegram.send(text)
        except Exception as e:          # the website keeps working when Telegram does not
            self.telegram_error = f"{type(e).__name__}"


class _RepoNotifier:
    """What one repository's Communication agent sees: replies are tagged with the repo."""

    def __init__(self, parent, label):
        self.parent, self.label = parent, label

    def send(self, text, buttons=None):
        self.parent.send(text, buttons, self.label)


def telegram_for(project):
    token = os.environ.get("TELEGRAM_TOKEN", "").strip()
    chat = (project.get("telegram_chat") or "").strip()
    if not token or not chat:
        return None
    from sidekick_agents.notifier import TelegramNotifier
    return TelegramNotifier(token, chat)


def make_repo(project, full):
    from sidekick_agents.repo import GitHubRepo
    try:
        return GitHubRepo(os.environ.get("GITHUB_TOKEN", "").strip() or None,
                          full, project.get("base") or None)
    except Exception as e:
        status = getattr(e, "status", None)
        if status == 404:
            raise UserError(f"GitHub cannot find {full} (or the server's token cannot see it).")
        if status in (401, 403):
            raise UserError("GitHub refused the request (token missing, wrong, or rate limited).")
        raise UserError(f"Could not open {full} on GitHub: {type(e).__name__}")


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
def repo_state(state, full, first):
    """Each repository of a chat keeps its own memory under 'repo:<owner/name>'.
    Chats made before multi-repo kept it at the top level; the first repo inherits that."""
    if f"repo:{full}" in state:
        return state[f"repo:{full}"]
    return {k: state[k] for k in STATE_KEYS if k in state} if first else {}


def create_project(repo, name="", base="", mode="warn_only", telegram_chat="", owner=""):
    full = ",".join(parse_repos(repo))
    mode = mode if mode in ("warn_only", "assisted") else "warn_only"
    telegram_chat = (telegram_chat or "").strip()
    if telegram_chat and not re.match(r"^-?\d{3,20}$|^@[A-Za-z0-9_]{4,40}$", telegram_chat):
        raise UserError("The Telegram chat id is a number like -1001234567890 (or @channelname).")
    db = get_db()
    project = db.create_project(name.strip()[:60] or full.replace(",", " + ")[:60], full,
                                (base or "").strip()[:100], mode, telegram_chat, str(owner)[:40])
    if owner:                                  # the creator owns the group chat and can invite others
        db.add_member(project["id"], owner, "owner")
        db.set_invite(project["id"], new_invite())
    return {**project, "role": "owner", "members": 1}


def new_invite():
    import secrets
    return secrets.token_urlsafe(9)


def join(code, user):
    """Join a group chat with its invite code (from the invite link)."""
    db = get_db()
    pid = db.project_by_invite(str(code or "").strip()) if code else None
    if not pid:
        raise UserError("That invite link is not valid any more. Ask the chat's owner for a new one.")
    if not db.role(pid, user["id"]):
        db.add_member(pid, user["id"], "member")
    return {**db.get_project(pid), "role": db.role(pid, user["id"]), "members": db.member_count(pid)}


def claim(ids, user):
    """Chats made before accounts existed belong to nobody; the first account that
    opens them from the same browser becomes their owner."""
    db = get_db()
    claimed = []
    for pid in list(ids)[:50]:
        try:
            db.get_project(pid)
        except KeyError:
            continue
        if db.member_count(pid) == 0:
            db.add_member(pid, user["id"], "owner")
            db.set_invite(pid, new_invite())
            claimed.append(pid)
    return claimed


def _scope(project, repos):
    names = ", ".join(repos)
    return (f"the project {project['name']} (repository {names})" if len(repos) == 1
            else f"the project {project['name']} (repositories {names})")


def _named_repos(text, repos):
    """Repos the message names, by owner/name or just name ("is R2 done in library-demo?")."""
    low = text.lower()
    hits = []
    for full in repos:
        short = full.split("/")[1].lower()
        if full.lower() in low or re.search(rf"(?<![\w-]){re.escape(short)}(?![\w-])", low):
            hits.append(full)
    return hits


def _pick_targets(text, sks, user_id):
    """Which repositories a sentence is for. Returns (repo list, clarification or None)."""
    repos = list(sks)
    if len(repos) == 1:
        return repos, None
    named = _named_repos(text, repos)
    if named:
        return named, None
    intents = {}
    for full, sk in sks.items():
        comm = sk.comm
        mine = [c for c in comm.pending.values() if c.requester == user_id]
        intents[full] = route(text, set(comm.states), len(mine) == 1, comm.states)
    deciders = [f for f, i in intents.items() if i.name in ("confirm", "reject")]
    if deciders:
        if len(deciders) == 1:
            return deciders, None
        return [], ("You have open proposals in " + " and ".join(deciders) +
                    ". Say which repository, for example \"confirm in " + deciders[0].split("/")[1] + "\".")
    workers = [f for f, i in intents.items() if i.name == "propose"]
    workers = [f for f in workers if getattr(sks[f].comm.states.get(intents[f].req), "status", "") != "met"] or workers
    if not workers:                  # "implement the missing feature": each repo lists its own options
        unclear = [f for f, i in intents.items() if i.name == "clarify"]
        if unclear:
            return unclear, None
    if len(workers) == 1:
        return workers, None
    if len(workers) > 1:
        return [], ("That could be for " + " or ".join(workers) + ". Which repository? Add its name, "
                    "for example \"" + text.rstrip(".?! ") + " in " + workers[0].split("/")[1] + "\".")
    if any(i.name in ("status", "gaps") for i in intents.values()):
        return repos, None                      # progress questions: every repository answers
    return repos[:1], None                      # chat: one answer that knows every repository


def run(project_id, kind, user_id=0, name="", text="", data="", tz=""):
    """kind: open | status | say | decide. Returns the new messages, the agent trace and the status.
    A chat may watch several repositories: each gets its own Sidekick (the same four agents)
    and its own memory; replies are tagged with the repository they are about."""
    db = get_db()
    project = db.get_project(project_id)
    repos = project_repos(project)
    multi = len(repos) > 1
    _set_timezone(tz)
    state = db.load_state(project_id)
    notifier = WebNotifier(telegram_for(project))
    llm = make_llm(project)
    sks, states = {}, {}
    for i, full in enumerate(repos):
        states[full] = repo_state(state, full, i == 0)
        sk = Sidekick(make_repo(project, full), notifier.for_repo(full if multi else ""), llm,
                      mode=project["mode"], approvers=(), store=_restore_store(states[full]),
                      reminder_hours=REMINDER_HOURS)
        _restore(sk, states[full])
        sk.comm.scope = _scope(project, repos)
        sks[full] = sk

    new = []
    user_id = int(user_id or 0)
    text = (text or "").strip()[:2000]
    if kind == "say":
        if not text:
            raise UserError("Type a message first.")
        new.append(db.add_message(project_id, f"user:{user_id}", name or "Someone", text))
        notifier.mirror(f"{name or 'Someone'} (on the website): {text}")
    seen = {f: len(sk.store.rows()) for f, sk in sks.items()}
    started = time.time()
    note = None
    if kind == "open":
        for full, sk in sks.items():           # first visit: full report; later: reminders only
            sk.tick(force=not states[full].get("states"))
    elif kind == "status" or (kind == "say" and text.lower() in ("/status", "status", "/gaps")):
        for sk in sks.values():
            sk.tick(force=True)
    elif kind == "say":
        targets, note = _pick_targets(text, sks, user_id)
        if multi and targets == repos[:1] and len(targets) == 1 and not _named_repos(text, repos):
            first = sks[targets[0]]           # one answer for the whole chat: give it every repo's facts
            first.comm.extra_facts = (f"(The status above is for {targets[0]}.)\n" + "\n".join(
                f"Repository {f}: " + gap_text(list(sk.comm.states.values()), [], sk.comm.warnings)
                for f, sk in sks.items() if f != targets[0] and sk.comm.states))
        for full in targets:
            sks[full].handle_text(text.removeprefix("/"), user_id, name)
    elif kind == "decide":
        _, _, pid = data.partition(":")
        owner = next((f for f, sk in sks.items() if pid in sk.comm.pending), repos[0])
        sks[owner].handle_callback(data, user_id)
    else:
        raise UserError("Unknown action.")

    trace, events = [], []
    for full, sk in sks.items():
        tag = {"repo": full} if multi else {}
        trace += [{"from": "you" if s == "system" else s, "to": t, "type": m, **tag} for s, t, m in sk.bus.trace]
        events += [{"agent": a, "event": e, "detail": (d or "")[:400], **tag}
                   for a, e, d in sk.store.rows()[seen[full]:]]
    rid = db.add_run(project_id, kind, trace, events) if trace else None
    if note:
        notifier.send(note)
    seen_text = set()
    for out, buttons, label in notifier.sent:
        if multi and not buttons and out in seen_text:
            continue                   # the same answer from every repo (e.g. the guardrail) shows once
        seen_text.add(out)
        author = f"Sidekick · {label.split('/')[1]}" if label else "Sidekick"
        new.append(db.add_message(project_id, "bot", author, out, [list(b) for b in buttons], rid))
    db.save_state(project_id, {f"repo:{f}": _snapshot(sk) for f, sk in sks.items()})
    return {
        "messages": new,
        "run": {"id": rid, "kind": kind, "trace": trace, "events": events,
                "seconds": round(time.time() - started, 2),
                "errors": [f"{a}: {e[:200]}" for sk in sks.values() for a, e in sk.bus.errors]},
        "status": status_view(sks, multi),
        "telegram_error": notifier.telegram_error,
    }


def status_view(sks, multi=False):
    reqs, warnings, pending = [], [], []
    for full, sk in sks.items():
        comm = sk.comm
        tag = {"repo": full} if multi else {}
        reqs += [{**asdict(s), **tag} for s in comm.states.values()]
        warnings += [(f"{full}: " if multi else "") + w for w in comm.warnings]
        pending += [{"id": c.id, "requirement": c.requirement, "files": c.files, "requester": c.requester,
                     **tag} for c in comm.pending.values()]
    first = next(iter(sks.values()))
    return {
        "requirements": reqs,
        "warnings": warnings,
        "pending": pending,
        "repos": list(sks),
        "agents": sorted(first.bus.agents),
        "model": getattr(first.voice.llm, "model", None) if first.voice and first.voice.llm else None,
        "last_report_at": max((sk.comm.last_report_at or 0 for sk in sks.values()), default=0) or None,
    }


def history(project_id, user=None):
    db = get_db()
    project = db.get_project(project_id)
    data = _status_from_state(project, db.load_state(project_id))
    out = {"project": project, "messages": db.messages(project_id), "runs": db.runs(project_id, 15),
           "status": data}
    if user is not None:
        role = db.role(project_id, user["id"])
        out["project"] = {**project, "role": role}
        out["members"] = db.members(project_id)
        out["invite"] = db.invite(project_id) if role == "owner" else None
    return out


def poll(project_id, after=0.0):
    """What other members said since `after` (the website asks every few seconds)."""
    db = get_db()
    project = db.get_project(project_id)
    msgs = db.messages(project_id, 100, after)
    out = {"messages": msgs, "members": db.members(project_id)}
    if msgs:
        out["status"] = _status_from_state(project, db.load_state(project_id))
        out["runs"] = db.runs(project_id, 15)
    return out


def _status_from_state(project, state):
    repos = project_repos(project)
    multi = len(repos) > 1
    reqs, warnings, pending, last = [], [], [], []
    for i, full in enumerate(repos):
        st = repo_state(state, full, i == 0)
        tag = {"repo": full} if multi else {}
        reqs += [{**r, **tag} for r in st.get("states", [])]
        warnings += [(f"{full}: " if multi else "") + w for w in st.get("warnings", [])]
        pending += [{"id": c["id"], "requirement": c["requirement"], "files": c["files"],
                     "requester": c["requester"], **tag} for c in st.get("pending", [])]
        last.append(st.get("last_report_at") or 0)
    return {"requirements": reqs, "warnings": warnings, "pending": pending, "repos": repos,
            "last_report_at": max(last, default=0) or None}


def update_project(project_id, fields):
    """Rename, change mode/chat/branch, or change which repositories the chat watches.
    A removed repository's memory is dropped; an added one starts fresh."""
    db = get_db()
    project = db.get_project(project_id)
    if "repo" in fields:
        old = project_repos(project)
        repos = parse_repos(fields["repo"])
        fields["repo"] = ",".join(repos)
        if old and old[0] not in repos:            # keep the first repo's legacy memory with it
            state = db.load_state(project_id)
            if f"repo:{old[0]}" not in state and state.get("states") is not None:
                db.save_state(project_id, {f"repo:{old[0]}": repo_state(state, old[0], True)})
        db.drop_state(project_id, [f"repo:{r}" for r in old if r not in repos])
    if "telegram_chat" in fields:
        t = (fields["telegram_chat"] or "").strip()
        if t and not re.match(r"^-?\d{3,20}$|^@[A-Za-z0-9_]{4,40}$", t):
            raise UserError("The Telegram chat id is a number like -1001234567890 (or @channelname).")
    return db.update_project(project_id, **fields)


def config():
    db = get_db()
    return {"storage": db.kind, "persistent": db.persistent,
            "groq": bool(os.environ.get("GROQ_API_KEY")),
            "model": os.environ.get("GROQ_MODEL", "openai/gpt-oss-20b"),
            "github_token": bool(os.environ.get("GITHUB_TOKEN")),
            "telegram": bool(os.environ.get("TELEGRAM_TOKEN")),
            "telegram_bot": telegram_bot_name(),
            "access_code": bool(os.environ.get("SIDEKICK_ACCESS_CODE")),     # needed to sign up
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


__all__ = ["UserError", "create_project", "join", "claim", "poll", "update_project", "run", "history", "config", "parse_repo", "parse_repos"]
