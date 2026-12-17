"""Plain-language routing with safe, deterministic requirement selection.

A requirement can be named by ID, title, or one of its missing file paths.
Anything that changes the repository still requires an explicit confirmation.
"""
from __future__ import annotations

import re
from dataclasses import dataclass


@dataclass
class Intent:
    name: str          # status | gaps | propose | confirm | reject | clarify | chat
    req: str = ""
    text: str = ""


REQ = re.compile(r"\bR\s?-?(\d+)\b", re.I)
QUESTION = re.compile(r"^\s*(is|are|was|were|what|whats|what's|how|why|did|does|do we|which|when|where|who)\b", re.I)
REQUEST = re.compile(r"\b(can you|could you|would you|will you|please|pls|let'?s|go ahead and|i want you to|i need you to|help me)\b", re.I)
VERBS = re.compile(r"\b(create|build|write|implement|add|make|draft|propose|finish|complete|handle|generate|develop|code|start|do|fix|take care of|work on|get|tackle|address|solve|improve)\b", re.I)
GAPS = re.compile(r"\b(missing|gaps?|unfinished|not done|left to do|remaining|todo|to-do|what('?s| is) left|what do we (still )?need|still need)\b", re.I)
STATUS = re.compile(r"\b(status|progress|how are we|where are we|how far|update me|summary|report)\b", re.I)
YES = re.compile(r"^\s*(confirm|confirmed|approve|approved|yes|yep|yeah|go ahead|do it|ok(ay)? confirm)\W*$", re.I)
NO = re.compile(r"^\s*(reject|rejected|cancel|no|nope|stop|never ?mind|don'?t)\W*$", re.I)
PRIORITY = re.compile(r"\b(highest|top|next|most important|highest priority|priority)\b", re.I)
STOP = {"a", "an", "and", "are", "can", "could", "do", "for", "from", "help", "i", "implement", "in", "it", "me", "missing", "of", "on", "please", "the", "to", "workflow", "with", "you"}


def mentioned(text, known):
    return [f"R{n}" for n in REQ.findall(text) if f"R{n}" in known]


def _words(value):
    return {w for w in re.findall(r"[a-z0-9]+", str(value).lower()) if len(w) > 1 and w not in STOP}


def _state_map(requirements):
    if not requirements:
        return {}
    if isinstance(requirements, dict):
        return requirements
    return {s.id: s for s in requirements}


def _match_requirement(text, states):
    """Return (best ID, ambiguous IDs); only match distinctive title/file words."""
    words = _words(text)
    scores = {}
    for req_id, state in states.items():
        title_words = _words(getattr(state, "title", ""))
        file_words = set()
        for path in getattr(state, "missing_files", []) or []:
            stem = str(path).rsplit("/", 1)[-1].rsplit(".", 1)[0].replace("_", " ").replace("-", " ")
            file_words |= _words(stem)
        # Titles are the strongest signal; file names provide a useful secondary cue.
        title_hits = words & title_words
        file_hits = words & file_words
        score = len(title_hits) * 3 + len(file_hits)
        if score:
            scores[req_id] = score
    if not scores:
        return "", []
    best = max(scores.values())
    winners = sorted(k for k, v in scores.items() if v == best)
    return (winners[0], []) if len(winners) == 1 else ("", winners)


def _priority_choice(states):
    """Choose the most urgent incomplete state; stable order breaks ties.
    Requirements Sidekick can actually draft (they have missing files) come first,
    so "do the top one" never lands on a gap that needs a human to edit files."""
    rank = {"failing": 0, "partial": 1, "missing": 2}
    open_ = [(i, s) for i, s in enumerate(states.values()) if getattr(s, "status", "") != "met"]
    draftable = [(i, s) for i, s in open_ if getattr(s, "missing_files", None)]
    candidates = [(rank.get(getattr(s, "status", "missing"), 3), i, s)
                  for i, s in (draftable or open_)]
    if not candidates:
        return ""
    return min(candidates, key=lambda item: (item[0], item[1]))[2].id


def route(text, known_reqs=(), has_one_pending=False, requirements=None):
    t = (text or "").strip()
    known = set(known_reqs)
    states = _state_map(requirements)
    if has_one_pending:
        if YES.match(t):
            return Intent("confirm", text=t)
        if NO.match(t):
            return Intent("reject", text=t)

    ids = mentioned(t, known)
    req = ids[0] if ids else ""
    asking = bool(QUESTION.match(t)) and not REQUEST.search(t)
    action = bool(VERBS.search(t) or REQUEST.search(t))

    # Resolve an unnamed requirement from its title or missing file names.
    ambiguous = []
    if not req and states and action:
        req, ambiguous = _match_requirement(t, states)

    if req and not asking and action:
        return Intent("propose", req=req, text=t)
    if ambiguous:
        choices = ", ".join(ambiguous)
        return Intent("clarify", text=f"I found more than one possible requirement ({choices}). Which one should I work on?")

    if action and states and not asking:     # "what should I do next?" is a question, not an order
        if PRIORITY.search(t):
            selected = _priority_choice(states)
            if selected:
                return Intent("propose", req=selected, text=t)
        incomplete = [s.id for s in states.values() if getattr(s, "status", "") != "met"]
        if len(incomplete) == 1:
            return Intent("propose", req=incomplete[0], text=t)
        if len(incomplete) > 1:
            choices = ", ".join(incomplete)
            return Intent("clarify", text=f"Sure — which requirement should I work on? The incomplete ones are {choices}. You can also describe the feature.")

    if GAPS.search(t):
        return Intent("gaps", req=req, text=t)
    if STATUS.search(t) or (req and asking):
        return Intent("status", req=req, text=t)
    return Intent("chat", req=req, text=t)
