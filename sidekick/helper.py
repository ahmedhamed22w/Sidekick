"""Helper Agent: proposes a change contract. Only new files, never edits."""
from __future__ import annotations

import uuid
from dataclasses import dataclass

from .monitor import Result


@dataclass
class Contract:
    id: str
    requirement: str
    title: str
    files: list[str]
    needs_edit: list[str]
    max_lines: int = 60
    status: str = "proposed"  # proposed -> frozen | rejected

    @property
    def branch(self) -> str:
        return f"sidekick/{self.requirement.lower()}"

    @property
    def buildable(self) -> bool:
        return bool(self.files) and not self.needs_edit

    def to_text(self) -> str:
        lines = [f"Proposed contract for {self.requirement} ({self.title})", ""]
        if self.files:
            lines.append("New files:")
            lines += [f"  + {f}" for f in self.files]
        if self.needs_edit:
            lines.append("Needs edits to existing files (not allowed):")
            lines += [f"  ! {f}" for f in self.needs_edit]
        lines += ["", f"Size limit: {self.max_lines} lines", f"Branch: {self.branch}"]
        return "\n".join(lines)


def propose_contract(result: Result, max_lines: int = 60) -> Contract:
    files, needs_edit = [], []
    for c in result.checks:
        if c.passed:
            continue
        if c.detail.endswith("not found"):
            files.append(c.target)
        else:
            needs_edit.append(c.target)
    return Contract(
        id=f"{result.id.lower()}-{uuid.uuid4().hex[:6]}",
        requirement=result.id,
        title=result.title,
        files=sorted(set(files)),
        needs_edit=sorted(set(needs_edit)),
        max_lines=max_lines,
    )
