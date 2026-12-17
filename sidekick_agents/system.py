"""Wires the four agents together."""
from __future__ import annotations

import time

from .bus import Bus
from .communication import CommunicationAgent
from .helper import HelperAgent
from .messages import HumanDecision, ProposalRequest, Tick, UserText
from .monitor import MonitorAgent
from .store import Store
from .verifier import VerifierAgent
from .voice import Voice


class Sidekick:
    def __init__(self, repo, notifier, llm=None, mode="warn_only", approvers=(),
                 store=None, run_tests=True, requirements_path="requirements.yaml",
                 reminder_hours=0, clock=time.time):
        self.bus = Bus()
        # Repeat the status every `reminder_hours` while a requirement is not met (0 = off).
        self.reminder_seconds = max(0.0, float(reminder_hours or 0)) * 3600
        self.clock = clock
        self.store = store or Store()
        self.monitor = MonitorAgent(self.bus, repo, requirements_path)
        # AI wording only when AI help is permitted (assisted). Warn-only never calls a model.
        self.voice = Voice(llm if mode == "assisted" and llm is not None else None)
        self.comm = CommunicationAgent(self.bus, notifier, self.store, mode, approvers, self.voice)
        self.comm.clock = clock
        self.helper = self.verifier = None
        if mode == "assisted" and llm is not None:   # warn-only: Helper and Verifier are off
            self.helper = HelperAgent(self.bus, llm, repo)
            self.verifier = VerifierAgent(self.bus, repo, run_tests)
        self.threaded = False

    def _go(self):
        if not self.threaded:
            self.bus.pump()

    def reminder_due(self):
        if not self.reminder_seconds:
            return False
        last = self.comm.last_report_at
        return last is not None and self.clock() - last >= self.reminder_seconds

    def tick(self, force=False):
        remind = self.reminder_due()
        if remind:                     # start the next interval now, so one reminder is sent per period
            self.comm.last_report_at = self.clock()
        self.bus.send("system", "monitor", Tick(force, remind))
        self._go()

    def handle_text(self, text, user_id, name=""):
        """A plain sentence from a person, no command needed."""
        self.bus.send("system", "communication", UserText(text, user_id, name))
        self._go()

    def propose(self, req_id, instructions, user_id):
        self.bus.send("system", "communication", ProposalRequest(req_id, instructions, user_id))
        self._go()

    def decide(self, proposal_id, approve, user_id):
        self.bus.send("system", "communication", HumanDecision(proposal_id, approve, user_id))
        self._go()

    def handle_callback(self, data, user_id):
        """Button data looks like 'confirm:<id>' or 'reject:<id>'."""
        action, _, pid = data.partition(":")
        if action in ("confirm", "reject") and pid:
            self.decide(pid, action == "confirm", user_id)

    def start(self):
        self.threaded = True
        self.bus.start()

    def stop(self):
        self.bus.stop()
        self.threaded = False
