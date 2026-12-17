"""Message bus and Agent base class. Each agent owns an inbox queue."""
from __future__ import annotations

import queue
import threading


class Bus:
    def __init__(self):
        self.agents = {}
        self.trace = []   # (sender, recipient, message type): evidence for the report
        self.errors = []
        self._stop = threading.Event()
        self._threads = []

    def register(self, agent):
        self.agents[agent.name] = agent

    def send(self, sender, to, msg):
        if to not in self.agents:
            raise KeyError(f"no agent named {to!r}")
        self.trace.append((sender, to, type(msg).__name__))
        self.agents[to].inbox.put(msg)

    def pump(self, limit=1000):
        """Deterministic mode: process messages until every inbox is empty."""
        steps = 0
        while steps < limit:
            progressed = False
            for agent in list(self.agents.values()):
                if agent.step():
                    progressed = True
                    steps += 1
            if not progressed:
                return steps
        raise RuntimeError("messages did not settle")

    def start(self):
        """Threaded mode: one thread per agent."""
        self._stop.clear()
        for agent in self.agents.values():
            t = threading.Thread(target=self._loop, args=(agent,), daemon=True)
            t.start()
            self._threads.append(t)

    def _loop(self, agent):
        while not self._stop.is_set():
            agent.step(timeout=0.2)

    def stop(self):
        self._stop.set()
        for t in self._threads:
            t.join(timeout=2)
        self._threads.clear()


class Agent:
    name = "agent"

    def __init__(self, bus):
        self.bus = bus
        self.inbox = queue.Queue()
        bus.register(self)

    def send(self, to, msg):
        self.bus.send(self.name, to, msg)

    def step(self, timeout=None):
        try:
            msg = self.inbox.get(block=timeout is not None, timeout=timeout)
        except queue.Empty:
            return False
        try:
            handler = getattr(self, "on_" + type(msg).__name__, None)
            if handler is None:
                raise TypeError(f"{self.name} cannot handle {type(msg).__name__}")
            handler(msg)
        except Exception as exc:  # one bad message must not kill the agent
            self.bus.errors.append((self.name, repr(exc)))
            if self.name != "communication" and "communication" in self.bus.agents:
                from .messages import Notice
                detail = " ".join(str(exc).split())[:200]
                self.send("communication", Notice(
                    f"{self.name} hit an error: {type(exc).__name__}" + (f": {detail}" if detail else "")))
        return True
