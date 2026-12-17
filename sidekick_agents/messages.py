"""Typed messages. Agents talk to each other only through these objects."""
from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class ReqState:
    id: str
    title: str
    owner: str
    status: str  # met | partial | missing | failing
    evidence: list = field(default_factory=list)
    missing_files: list = field(default_factory=list)
    sections: dict = field(default_factory=dict)


@dataclass
class Contract:
    """What the human confirmed. Nothing outside it may be written."""
    id: str
    requirement: str
    title: str
    files: list
    sections: dict
    instructions: str
    requester: int
    branch: str
    max_lines: int = 120
    max_bytes: int = 12000


class Message:
    pass


@dataclass
class Tick(Message):
    force: bool = False
    remind: bool = False   # periodic reminder: spoken only while something is not met


@dataclass
class GapReport(Message):
    states: list
    changed: list
    force: bool = False   # an explicit ask ("status"): never swallowed by spam control
    warnings: list = field(default_factory=list)   # e.g. a requirement listed twice
    remind: bool = False


@dataclass
class ProposalRequest(Message):
    req_id: str
    instructions: str
    user_id: int


@dataclass
class UserText(Message):
    """A plain-language message from a person (no command needed)."""
    text: str
    user_id: int
    name: str = ""      # the sender's first name, so replies never guess who asked


@dataclass
class HumanDecision(Message):
    proposal_id: str
    approve: bool
    user_id: int


@dataclass
class ConfirmedContract(Message):
    contract: Contract


@dataclass
class DraftReady(Message):
    contract: Contract
    files: dict
    attempt: int


@dataclass
class Verdict(Message):
    contract: Contract
    files: dict
    attempt: int
    ok: bool
    issues: list
    steps: list


@dataclass
class Published(Message):
    contract: Contract
    branch: str
    url: str
    steps: list
    attempts: int = 1
    record_path: str = ""
    links: dict = field(default_factory=dict)   # branch / compare / files
    drafted_by: str = ""


@dataclass
class Failed(Message):
    contract: Contract
    reason: str
    issues: list = field(default_factory=list)


@dataclass
class Notice(Message):
    text: str
