"""Communication Agent: the only agent that talks to people.

Facts always come from templates filled with other agents' results. In assisted
mode a Voice may rewrite the wording like a teammate, but a checker rejects any
rewrite that changes the facts, and links are appended verbatim (never model text).
The contract a person approves is always the exact template.
"""
from __future__ import annotations

import time
from collections import deque

from datetime import datetime

from .bus import Agent
from .contracts import ContractRefused, build_contract
from .intent import route, mentioned
from .voice import OFF_TOPIC
from .messages import (ConfirmedContract, Failed, GapReport, HumanDecision, Notice,
                       ProposalRequest, Published, Tick, UserText)

HELP_WARN = ("I can tell you what is missing or how far we are. Just ask, for example "
             "\"what's missing?\". AI help is off, so I only report and never write anything.")
HELP_ASSISTED = ("I can tell you what is missing, or help implement a missing feature. "
                 "Just describe what you want changed; I will identify the matching requirement "
                 "and show you a proposal. Nothing happens until you confirm.")
OFF_TOPIC_REPLY = ("I can only help with {scope}: its requirements, code, tests, progress and "
                   "what to do next. Try asking \"what's missing?\" or \"who owns the open work?\"")


def gap_text(states, changed, warnings=()):
    met = sum(1 for s in states if s.status == "met")
    notes = [f"Note: {w}" for w in warnings]
    if not states:
        return "\n".join(["requirements.yaml lists no requirements yet."] + notes)
    if met == len(states):
        return "\n".join([f"All {len(states)} requirements are met. The project counts as done."] + notes)
    now = {s.id: s.status for s in states}
    lines = [f"Status update: {met} of {len(states)} requirements met."]
    if changed:
        lines.append("Changed: " + ", ".join(f"{i} is now {now[i]}" for i in changed if i in now))
    for s in states:
        if s.status != "met":
            lines.append(f"- {s.id} {s.title} [{s.status}] owner {s.owner}: " + "; ".join(s.evidence))
    return "\n".join(lines + notes)


def contract_text(c):
    return (f"Proposal {c.id}: {c.requirement} {c.title}\n"
            f"New files only (nothing existing is edited): {', '.join(c.files)}\n"
            f"Limits: {c.max_lines} lines in total, branch {c.branch}.\n"
            "Confirm lets the Helper draft it. The Verifier checks the draft against this "
            "contract before anything is published. Only the requester can decide.")


def link_footer(msg):
    """Links come from the repo adapter and the contract, never from a model."""
    lines = ["Verifier checked:"] + [f"  ok: {s}" for s in msg.steps]
    links = msg.links or {}
    if links.get("compare"):
        lines += ["", f"See exactly what changed: {links['compare']}"]
    files = links.get("files", {})
    if files:
        lines.append("Files:")
        lines += [f"  {p}: {u}" for p, u in files.items() if p != msg.record_path]
    if msg.record_path and msg.record_path in files:
        lines += ["", f"Change record (documents this edit): {files[msg.record_path]}"]
    lines += ["", "Nothing was merged. Review it, then merge it yourself if it is right."]
    return "\n".join(lines)


class CommunicationAgent(Agent):
    name = "communication"

    def __init__(self, bus, notifier, store, mode="warn_only", approvers=(), voice=None):
        super().__init__(bus)
        self.notifier, self.store, self.mode, self.voice = notifier, store, mode, voice
        self.approvers = {int(a) for a in approvers}
        self.states = {}
        self.warnings = []
        self.last_signature = None
        self.last_report_at = None     # when the status was last posted (for reminders)
        self.clock = time.time
        self.asked = []                 # questions waiting for the fresh repo check
        self.history = deque(maxlen=8)  # recent chat turns, so replies follow the conversation
        self.scope = "this project"     # what the chat is about (set by the website: its repos)
        self.extra_facts = ""           # status of the chat's other repositories, if any
        self.pending = store.load_pending()

    def say(self, text, buttons=None, event="message", dynamic=None, footer=""):
        if dynamic is None:
            dynamic = buttons is None            # approval contracts stay exact
        if dynamic and self.voice is not None:
            out = self.voice.rewrite(text, footer)
        else:
            out = text + (("\n\n" + footer) if footer else "")
        self.store.log(self.name, event, out)
        self.notifier.send(out, buttons)

    # ---- reports -----------------------------------------------------------
    def on_GapReport(self, msg: GapReport):
        self.states = {s.id: s for s in msg.states}
        self.warnings = list(msg.warnings)
        signature = (tuple(sorted((s.id, s.status) for s in msg.states)), tuple(msg.warnings))
        unmet = any(s.status != "met" for s in msg.states) or not msg.states
        if msg.remind and not msg.changed and not msg.force:
            if not unmet:                       # everything is met: reminders stay silent
                return
        elif signature == self.last_signature and not msg.force:   # spam control, unless asked
            return
        self.last_signature = signature
        if msg.force and self.asked:          # answer the person's question, not a generic report
            asked, self.asked = self.asked, []
            for q in asked:
                self._small_talk(q)
            return
        self.last_report_at = self.clock()
        self.say(gap_text(msg.states, msg.changed, msg.warnings), event="reminder" if msg.remind else "gap_report")

    # ---- proposals ---------------------------------------------------------
    def on_ProposalRequest(self, msg: ProposalRequest):
        if self.mode != "assisted" or "helper" not in self.bus.agents:
            self.say("AI help is off (warn-only mode). I can only report gaps.")
            return
        if self.approvers and msg.user_id not in self.approvers:
            self.say("You are not on the approver list for drafts.", event="refused")
            return
        state = self.states.get(msg.req_id.upper())
        if state is None:
            self.say(f"I do not know a requirement called {msg.req_id}.", event="refused")
            return
        try:
            contract = build_contract(state, msg.instructions, msg.user_id)
        except ContractRefused as e:
            self.say(str(e), event="refused")
            return
        replaced = [c for c in self.pending.values()
                    if c.requirement == contract.requirement and c.requester == contract.requester]
        for old in replaced:                         # one open proposal per requirement and person
            del self.pending[old.id]
            self.store.drop_pending(old.id)
            self.store.log(self.name, "superseded", old.id)
        if replaced:
            self.say(f"This replaces your earlier proposal {', '.join(c.id for c in replaced)} "
                     f"for {contract.requirement}; that one can no longer be confirmed.",
                     event="superseded", dynamic=False)
        self.pending[contract.id] = contract
        self.store.save_pending(contract)
        self.say(contract_text(contract),
                 [("Confirm", f"confirm:{contract.id}"), ("Reject", f"reject:{contract.id}")],
                 event="proposal")

    def on_HumanDecision(self, msg: HumanDecision):
        contract = self.pending.get(msg.proposal_id)
        if contract is None:
            self.say("That proposal does not exist or has already been decided.", event="refused", dynamic=False)
            return
        if msg.user_id != contract.requester:
            self.say(f"Only the person who requested proposal {contract.id} can confirm or reject it. "
                     "Ask them, or describe the change yourself to get your own proposal.",
                     event="refused", dynamic=False)
            return
        del self.pending[contract.id]
        self.store.drop_pending(contract.id)
        if not msg.approve:
            self.say(f"Proposal {contract.id} rejected. Nothing was drafted or written.", event="rejected", dynamic=False)
            return
        self.store.log(self.name, "confirmed", contract.id)
        self.say(f"Confirmed {contract.id}. The Helper is drafting; the Verifier will check it.", dynamic=False)
        self.send("helper", ConfirmedContract(contract))

    # ---- plain language ----------------------------------------------------
    def on_UserText(self, msg: UserText):
        known = set(self.states)
        mine = [c for c in self.pending.values() if c.requester == msg.user_id]
        if len(mine) > 1:
            decision = self._pick_decision(msg.text, mine)
            if decision is not None:
                if isinstance(decision, str):
                    self.say(decision, event="clarification", dynamic=False)
                else:
                    self.on_HumanDecision(HumanDecision(decision[0].id, decision[1], msg.user_id))
                return
        intent = route(msg.text, known, len(mine) == 1, self.states)
        if intent.name == "chat" and self.voice is not None and mentioned(msg.text, known):
            picked = self.voice.classify(msg.text, known, len(mine) == 1)
            if picked:
                name, req = picked
                intent.name, intent.req = name, req
        self.store.log(self.name, "heard", f"{intent.name} {intent.req}".strip())
        if intent.name in ("status", "gaps"):
            # A real question ("is R5 done?") gets an answer to that question, written from
            # fresh facts; only the bare /status command gets the full report.
            if self.voice is not None and self.voice.enabled and msg.text.strip().lower() not in ("status", "gaps"):
                self.asked.append(msg)
            self.send("monitor", Tick(True))          # fresh look at the repo, always spoken
        elif intent.name == "propose":
            ask = msg.text.strip()
            state = self.states.get(intent.req)
            if state is not None and len(ask.split()) < 6:
                ask = f"Implement '{state.title}'. {ask}"
            self.on_ProposalRequest(ProposalRequest(intent.req, ask, msg.user_id))
        elif intent.name in ("confirm", "reject"):
            self.on_HumanDecision(HumanDecision(mine[0].id, intent.name == "confirm", msg.user_id))
        elif intent.name == "clarify":
            if self.voice is not None and self.voice.on_topic(msg.text, self._project_brief()) is False:
                self._off_topic(msg)           # guardrail: "write me a poem" is not project work
                return
            self.say(intent.text, event="clarification", dynamic=False)
        else:
            self._small_talk(msg)

    def _now(self):
        try:
            return datetime.fromtimestamp(self.clock()).astimezone()
        except (OSError, OverflowError, ValueError):    # Windows rejects some timestamps
            return datetime.now().astimezone()

    def _model_name(self):
        llm = getattr(self.voice, "llm", None)
        return getattr(llm, "model", "") if llm is not None else ""

    @staticmethod
    def _pick_decision(text, mine):
        """With several open proposals a bare "confirm" is ambiguous. Accept it only
        when the text names one proposal (its id or its requirement)."""
        words = text.strip().split()
        if not words:
            return None
        head = words[0].lower().strip(".,!:")
        if head in ("confirm", "confirmed", "approve", "approved", "yes"):
            approve = True
        elif head in ("reject", "rejected", "cancel", "no"):
            approve = False
        else:
            return None
        rest = {w.strip(".,!:").lower() for w in words[1:]}
        hits = [c for c in mine if c.id.lower() in rest or c.requirement.lower() in rest]
        if len(hits) == 1:
            return hits[0], approve
        listed = ", ".join(f"{c.id} ({c.requirement})" for c in mine)
        return (f"You have {len(mine)} open proposals: {listed}. Use its button, or say "
                f"\"{head} <proposal id or requirement>\", for example \"{head} {mine[0].requirement}\".")

    def _project_brief(self):
        reqs = "; ".join(f"{s.id} {s.title}" for s in self.states.values())
        return f"{self.scope}. Requirements: {reqs or 'not checked yet'}."

    def _off_topic(self, msg):
        reply = OFF_TOPIC_REPLY.format(scope=self.scope)
        self.store.log(self.name, "off_topic", msg.text[:200])
        self.history.append((msg.name or "teammate", msg.text))
        self.history.append(("Sidekick", reply))
        self.say(reply, event="chat", dynamic=False)

    def _small_talk(self, msg):
        facts = (gap_text(list(self.states.values()), [], self.warnings) if self.states
                 else "I have not checked the repository yet.")
        met = [f"{st.id} {st.title} (owner {st.owner})" for st in self.states.values() if st.status == "met"]
        if met:                       # name the finished ones too, so the model never guesses
            facts += "\nAlready met (done): " + "; ".join(met) + "."
        if self.extra_facts:
            facts += "\n" + self.extra_facts
        now = self._now()
        model = self._model_name()
        context = (f"Asked by: {msg.name or 'a teammate'}. This chat is about {self.scope}. Local time now: {now:%H:%M} ({now.tzname()}) "
                   f"on {now:%A %d %B %Y}. Your AI model: {model + ' on Groq' if model else 'none (AI help is off)'}. "
                   f"Mode: {self.mode} ({'you can draft missing files after the requester confirms' if self.mode == 'assisted' else 'you only report, you never write files'}). "
                   "Status facts come from plain rules that read the repo and CI.")
        who = msg.name or "teammate"
        reply = (self.voice.chat(msg.text, facts, context, list(self.history))
                 if self.voice is not None else None)
        if reply == OFF_TOPIC:            # guardrail: only this project is discussed
            self._off_topic(msg)
            return
        if reply is None:
            reply = HELP_ASSISTED if self.mode == "assisted" else HELP_WARN
        self.history.append((who, msg.text))
        self.history.append(("Sidekick", reply))
        self.say(reply, event="chat", dynamic=False)

    # ---- results -----------------------------------------------------------
    def on_Published(self, msg: Published):
        c = msg.contract
        self.store.save_change(c.id, c.requirement, c.requester, msg.branch, {
            "files": list(msg.links.get("files", {})) or c.files, "attempts": msg.attempts,
            "record": msg.record_path, "compare": msg.links.get("compare", ""),
            "steps": msg.steps, "drafted_by": msg.drafted_by})
        draft = (f"Published {c.requirement} {c.title} to a new branch {msg.branch}. "
                 f"It adds {', '.join(c.files)} and a change record, "
                 f"after {msg.attempts} draft attempt{'s' if msg.attempts != 1 else ''}. "
                 "The base branch is untouched.")
        self.say(draft, event="published", footer=link_footer(msg))

    def on_Failed(self, msg: Failed):
        detail = "\n".join("  - " + i for i in msg.issues)
        self.say(f"{msg.contract.requirement}: {msg.reason}", event="failed", footer=detail)

    def on_Notice(self, msg: Notice):
        self.say(msg.text, event="notice")
