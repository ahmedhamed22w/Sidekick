"""Rules that turn a gap into a change contract. Never touches finished work."""
from __future__ import annotations

import re
import uuid

from .messages import Contract

ALLOWED = re.compile(r"^(app|tests|docs)/[\w.-]+\.(py|md)$")


class ContractRefused(Exception):
    pass


def build_contract(state, instructions, user_id, max_files=4, max_lines=120):
    if state.status == "met":
        raise ContractRefused(f"{state.id} is already met. Finished work is never touched.")
    files = list(state.missing_files)
    if not files:
        raise ContractRefused(
            f"{state.id}: every file already exists, so fixing it means editing existing work. "
            "Sidekick only creates missing files. Ask a teammate to fix it.")
    bad = [f for f in files if not ALLOWED.match(f)]
    if bad:
        raise ContractRefused(f"{state.id}: path not allowed for drafting: {', '.join(bad)}")
    if len(files) > max_files:
        raise ContractRefused(f"{state.id} needs {len(files)} files; the limit is {max_files}.")
    files.sort(key=lambda p: 0 if p.startswith("tests/") else 1 if p.startswith("app/") else 2)
    return Contract(
        id=uuid.uuid4().hex[:8], requirement=state.id, title=state.title, files=files,
        sections={f: s for f, s in state.sections.items() if f in files},
        instructions=instructions.strip()[:1000], requester=user_id,
        branch=f"sidekick/{state.id.lower()}", max_lines=max_lines)
