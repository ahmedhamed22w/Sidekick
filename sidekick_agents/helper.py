"""Helper Agent: drafts missing files after the human confirms. Groq lives here only."""
from __future__ import annotations

from .bus import Agent
from .llm import LLMError
from .messages import ConfirmedContract, DraftReady, Failed, Published, Verdict
from .records import record_path, render_record


class HelperAgent(Agent):
    name = "helper"

    def __init__(self, bus, llm, repo, max_attempts=3):
        super().__init__(bus)
        self.llm, self.repo, self.max_attempts = llm, repo, max_attempts

    def _attempt(self, contract, attempt, feedback):
        stale = [p for p in contract.files if self.repo.file_exists(p)]
        if stale:
            self.send("communication", Failed(contract, f"{stale} already exist now; nothing was written."))
            return
        try:
            files = self.llm.draft(contract, feedback)
        except LLMError as e:
            self.send("communication", Failed(contract, f"The AI draft failed: {e}"))
            return
        self.send("verifier", DraftReady(contract, files, attempt))

    def on_ConfirmedContract(self, msg: ConfirmedContract):
        self._attempt(msg.contract, 1, [])

    def on_Verdict(self, msg: Verdict):
        c = msg.contract
        if msg.ok:
            stale = [p for p in msg.files if self.repo.file_exists(p)]
            if stale:
                self.send("communication", Failed(c, "The base branch changed; the draft was not published.", stale))
                return
            drafted_by = f"Groq model {getattr(self.llm, 'model', 'unknown')}"
            rec = record_path(c)
            if self.repo.file_exists(rec):                      # never overwrite anything
                rec = rec.replace(".md", f"-{msg.attempt}.md")
            publish = dict(msg.files)
            publish[rec] = render_record(c, msg.steps, msg.attempt, drafted_by, list(msg.files))
            branch, url = self.repo.publish(c.branch, publish, f"Sidekick: {c.requirement} {c.title}")
            links = self.repo.links(branch, list(publish)) if hasattr(self.repo, "links") else {}
            self.send("communication", Published(c, branch, url, msg.steps, msg.attempt, rec, links, drafted_by))
        elif msg.attempt < self.max_attempts:
            self._attempt(c, msg.attempt + 1, msg.issues)
        else:
            self.send("communication", Failed(
                c, f"The Verifier rejected {msg.attempt} drafts. Nothing was published.", msg.issues))
