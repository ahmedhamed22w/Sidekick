"""Voice: makes Sidekick sound like a teammate without letting a model state facts.

The facts always come from the other agents (templates). The model only rewrites
the wording, and a checker rejects the rewrite if it adds an ID, file, number or
link that is not in the original, drops one that matters, or contains a URL.
Links are never written by the model: they are appended verbatim as a footer.
If anything fails, the plain template is sent instead. AI wording is used only
in assisted mode (when AI help is not permitted, nothing here calls a model).
"""
from __future__ import annotations

import json
import re

from .llm import LLMError

REWRITE = """You are Sidekick, a friendly member of a student project team, writing in the
team chat. Rewrite the DRAFT in your own natural, warm voice, like a teammate would:
short, direct, no corporate tone. One to four sentences; a short list is fine when
several requirements are involved.
Rules: use only facts that are in the draft. Keep every requirement ID (like R4),
file path and number the draft mentions. Never add links, files, requirements,
promises, or claims that you ran, merged or changed anything. Plain text, no
markdown fences, no emojis spam. Return only the message."""

CHAT = """You are Sidekick, a friendly teammate in a student project group chat. Answer
in one to three short sentences, in plain text, like a real teammate. You can only
talk: in chat you cannot read files, run tests or change anything, so never say you did.
Use only the project facts given. If someone wants a missing file drafted, tell them
they can describe the feature in plain language; Sidekick will identify the requirement,
show a contract, and wait for confirmation before anything happens. Never invent requirements, files,
links or results. Input is JSON with "facts" and "message"."""

CLASSIFY = """Classify the user's message for a project bot. Reply with JSON only:
{"intent": "status" | "gaps" | "propose" | "confirm" | "reject" | "chat", "req": "R<number>" or ""}
status/gaps: they ask how the project or a requirement stands. propose: they ask you to
create/draft a missing requirement (req is required, selected from known requirement IDs).
confirm/reject: they answer a pending proposal. chat: anything else. Never invent a
requirement that is not in "known". Requirement titles and missing file paths are provided
as context and may be used to identify the best matching known ID."""

ID = re.compile(r"\bR\d+\b", re.I)
PATH = re.compile(r"[\w./-]+\.(?:py|md|yaml|yml|txt)\b|\bsidekick/[\w-]+")
NUM = re.compile(r"\b\d+\b")
URL = re.compile(r"https?://|www\.|fake://", re.I)


def _facts(text):
    return ({m.upper() for m in ID.findall(text)}, set(PATH.findall(text)), set(NUM.findall(text)))


def check(out, source, require_all=True, extra=""):
    """True only if the rewrite adds no new fact and (optionally) keeps the key ones."""
    if not out or len(out) > 900 or "```" in out or URL.search(out):
        return False
    o_ids, o_paths, o_nums = _facts(out)
    s_ids, s_paths, s_nums = _facts(source + " " + extra)
    if o_ids - s_ids or o_paths - s_paths or o_nums - s_nums:
        return False
    if require_all:
        src_ids, src_paths, _ = _facts(source)
        if src_ids - o_ids or src_paths - o_paths:
            return False
    return True


class Voice:
    def __init__(self, llm=None):
        self.llm = llm
        self.used = 0        # rewrites accepted
        self.fallbacks = 0   # rewrites rejected or failed -> plain template sent

    @property
    def enabled(self):
        return self.llm is not None and hasattr(self.llm, "chat")

    def rewrite(self, draft, footer=""):
        text = draft
        if self.enabled:
            try:
                out = self.llm.chat(REWRITE, draft, 600).strip()
                if check(out, draft):
                    text, self.used = out, self.used + 1
                else:
                    self.fallbacks += 1
            except LLMError:
                self.fallbacks += 1
        return text + (("\n\n" + footer) if footer else "")

    def chat(self, message, facts):
        if self.enabled:
            try:
                out = self.llm.chat(CHAT, json.dumps({"facts": facts, "message": message}, ensure_ascii=False), 500)
                if check(out.strip(), facts, require_all=False, extra=message):
                    self.used += 1
                    return out.strip()
            except LLMError:
                pass
            self.fallbacks += 1
        return None

    def classify(self, message, known, has_pending):
        """Model fallback for sentences the rules do not understand. The answer is
        validated against a fixed list, so it can only pick an action, never invent one."""
        if not self.enabled:
            return None
        try:
            raw = self.llm.chat(CLASSIFY, json.dumps(
                {"message": message, "known": sorted(known), "pending_proposal": has_pending}), 300)
            data = json.loads(raw[raw.index("{"): raw.rindex("}") + 1])
        except (LLMError, ValueError):
            return None
        intent, req = str(data.get("intent", "")), str(data.get("req", "")).upper()
        if intent not in {"status", "gaps", "propose", "confirm", "reject", "chat"}:
            return None
        if intent in ("confirm", "reject") and not has_pending:
            return None
        if intent == "propose" and req not in known:
            return None
        return intent, (req if req in known else "")
