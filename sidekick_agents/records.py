"""The change record: a readable document of every edit Sidekick publishes.
Built by code from known facts (never by a model) and committed into the same branch."""
from __future__ import annotations

from datetime import datetime, timezone


def record_path(contract):
    return f"docs/changes/{contract.requirement.lower()}-{contract.id}.md"


def render_record(contract, steps, attempts, drafted_by, files, now=None):
    now = now or datetime.now(timezone.utc)
    ask = " ".join(contract.instructions.split())[:600]
    lines = [
        f"# Sidekick change record: {contract.requirement} {contract.title}", "",
        f"- Change ID: {contract.id}",
        f"- Requirement: {contract.requirement} {contract.title}",
        f"- Requested and confirmed by: Telegram user {contract.requester} (only the requester can confirm)",
        f"- Time (UTC): {now.strftime('%Y-%m-%d %H:%M')}",
        f"- Branch: {contract.branch} (the base branch was not touched; nothing was merged)",
        f"- Drafted by: {drafted_by}",
        f"- Draft attempts needed: {attempts}", "",
        "## What was asked", "", f"> {ask}", "",
        "## Files created (new files only, no existing file was edited)", ""]
    lines += [f"- {p}" for p in files]
    lines += ["", "## Verifier checks", ""] + [f"- {s}" for s in steps]
    lines += ["", "## Review", "",
              "Open the compare link in the Telegram message, read the diff, and merge only if it is what you meant.", ""]
    return "\n".join(lines)
