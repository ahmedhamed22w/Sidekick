"""Bounded file proposals and validation for Telegram review."""
from __future__ import annotations

import ast
import difflib
import html
import json
import re
import uuid
from collections.abc import Mapping
from dataclasses import dataclass, field
from types import MappingProxyType

from .monitor import Result


@dataclass
class Contract:
    id: str
    requirement: str
    title: str
    files: list[str]
    needs_edit: list[str]
    max_lines: int = 60
    sections: dict[str, tuple[str, ...]] = field(default_factory=dict)
    status: str = "proposed"
    suffix: str = ""
    editing: bool = False

    @property
    def branch(self) -> str:
        return f"sidekick/{self.requirement.lower()}{self.suffix}"

    @property
    def buildable(self) -> bool:
        return bool(self.files) and not self.needs_edit

    def to_text(self) -> str:
        lines = [f"Proposed contract for {self.requirement} ({self.title})", ""]
        if self.files:
            lines.append("New files:")
            lines += [f"  + {f}" for f in self.files]
        if self.needs_edit:
            lines.append("Existing files require /edit:")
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
        id=f"{result.id.lower()}-{uuid.uuid4().hex[:12]}",
        requirement=result.id,
        title=result.title,
        files=sorted(set(files)),
        needs_edit=sorted(set(needs_edit)),
        max_lines=max_lines,
        sections={c.target: c.sections for c in result.checks if c.sections},
    )


class DraftError(ValueError):
    """Safe to display to the user. Never include raw provider error text."""


def edit_contract(paths: list[str]) -> Contract:
    key = uuid.uuid4().hex[:12]
    contract = Contract(f"edit-{key}", f"edit-{key}", "Edit existing files", paths, [],
                        editing=True)
    check_scope(contract)
    return contract


def check_scope(contract: Contract) -> None:
    if not contract.buildable or not re.fullmatch(r"[A-Za-z0-9_-]{1,30}", contract.requirement):
        raise DraftError("This proposal needs a human review of the requirement.")
    if contract.editing and len(contract.files) > 4:
        raise DraftError("Choose up to four Python files per edit.")
    for path in contract.files:
        if contract.editing:
            if not re.fullmatch(r"(?:app|tests)/(?:[A-Za-z_]\w*/)*[A-Za-z_]\w*\.py", path, re.ASCII):
                raise DraftError("Choose existing Python files under app/ or tests/.")
            continue
        if not re.fullmatch(r"(?:app/[A-Za-z]\w*\.py|tests/test_\w+\.py|docs/[A-Za-z][\w-]*\.md)", path, re.ASCII):
            raise DraftError("Only new app modules, test modules and Markdown reports are supported.")
    if len({p.casefold() for p in contract.files}) != len(contract.files):
        raise DraftError("Two filenames differ only by case.")


def _unique(pairs):
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise DraftError("The model returned a duplicate filename or field.")
        obj[key] = value
    return obj


def check_source(text: str) -> None:
    if re.search(r"[\x00-\x08\x0b-\x1f\x7f\u200b-\u200f\u202a-\u202e\u2066-\u2069\ud800-\udfff\ufeff]", text):
        raise DraftError("Unsupported control characters in source.")
    if re.search(r"(?:gsk_|github_pat_|gh[pousr]_|sk-)[\w-]{15,}|\d{7,}:[\w-]{28,}|-----BEGIN [ A-Z]*PRIVATE KEY-----", text):
        raise DraftError("Possible embedded credential. Remove it before editing.")


def parse_draft(raw: str | None, contract: Contract, originals: Mapping[str, str] | None = None) -> dict[str, str]:
    check_scope(contract)
    if contract.editing and (not originals or set(originals) != set(contract.files)):
        raise DraftError("Missing original files. Retry /edit.")
    if originals and not contract.editing:
        raise DraftError("A new-file proposal cannot edit existing files.")
    try:
        obj = json.loads(raw or "", object_pairs_hook=_unique)
    except (json.JSONDecodeError, RecursionError, TypeError) as exc:
        raise DraftError("Invalid JSON from the model. Retry your request.") from exc
    if not isinstance(obj, dict) or set(obj) != {"files"}:
        raise DraftError("Expected a JSON object containing files.")
    files = obj["files"]
    if not isinstance(files, dict) or set(files) != set(contract.files):
        raise DraftError("Generated filenames differ from the requested files.")
    result = {}
    changes = 0
    for path in contract.files:
        source = files[path]
        if not isinstance(source, str) or not source.strip():
            raise DraftError(f"Missing content for {path}.")
        source = source.replace("\r\n", "\n")
        check_source(source)
        if originals:
            original = originals[path]
            source = source.rstrip("\n") + ("\n" if original.endswith("\n") else "")
            if "\r\n" in original:
                source = source.replace("\n", "\r\n")
            if source == original:
                raise DraftError(f"No changes to {path}. Refine the request or omit that file.")
            matcher = difflib.SequenceMatcher(None, original.splitlines(True), source.splitlines(True), autojunk=False)
            changes += sum(b-a + d-c for op,a,b,c,d in matcher.get_opcodes() if op != "equal")
        else:
            source = source.rstrip() + "\n"
            changes += len(source.splitlines())
        if len(source) > (12000 if originals else 3500):
            raise DraftError(f"{path} is too large for a review. Ask for a smaller draft.")
        if path.endswith(".py"):
            try:
                tree = ast.parse(source)
                compile(tree, path, "exec")  # Check syntax, never execute output.
            except (SyntaxError, ValueError, RecursionError) as exc:
                raise DraftError(f"Invalid Python in {path}. Retry the request.") from exc
            if not tree.body or all(isinstance(n, (ast.Pass, ast.Expr)) for n in tree.body):
                raise DraftError(f"{path} has no implementation.")
            if path.startswith("tests/") and path.split("/")[-1].startswith("test_") and not any(
                isinstance(f, ast.FunctionDef) and f.name.startswith("test_")
                and any(isinstance(n, ast.Assert) for n in ast.walk(f))
                for f in tree.body
            ):
                raise DraftError(f"{path} needs a pytest function with an assertion.")
        else:
            headings = {s.strip().casefold() for s in re.findall(r"^#{1,6}[ \t]+(.+?)[ \t]*#*[ \t]*$", source, re.M)}
            if any(s.casefold() not in headings for s in contract.sections.get(path, ())):
                raise DraftError(f"Required headings are missing from {path}.")
        result[path] = source
    if changes > contract.max_lines:
        raise DraftError(f"Draft exceeds the {contract.max_lines}-line limit. Ask for a smaller change.")
    return result


@dataclass(frozen=True)
class Review:
    contract: Contract
    requested_by: int
    base_sha: str
    files: Mapping[str, str]
    originals: Mapping[str, str] = field(default_factory=dict)

    def __post_init__(self):
        object.__setattr__(self, "files", MappingProxyType(dict(self.files)))
        object.__setattr__(self, "originals", MappingProxyType(dict(self.originals)))

    def edit_preview(self, branch: str, preview_only: bool) -> str:
        parts = []
        for path, source in self.files.items():
            lines = difflib.unified_diff(
                self.originals[path].splitlines(keepends=True), source.splitlines(keepends=True),
                fromfile="a/" + path, tofile="b/" + path, n=3,
            )
            for line in lines:
                parts.append(line.rstrip("\r\n") + "\n")
                if not line.endswith("\n"):
                    parts.append("\\ No newline at end of file\n")
        diff = "".join(parts)
        title = "Preview only · GitHub writes disabled" if preview_only else "Review edits"
        header = f"{title}\nBase {branch} @ {self.base_sha[:10]}\n"
        if not preview_only:
            header += f"New branch {self.contract.branch}\n"
        if not diff or len((header + diff).encode("utf-16-le")) // 2 > 3950:
            raise DraftError("The full diff must fit one message. Request a smaller edit.")
        return f"<b>{html.escape(header)}</b><pre>{html.escape(diff)}</pre>"

    def preview(self) -> str:
        text = self.contract.to_text() + f"\nBase: {self.base_sha[:10]}\n"
        text += "\n".join(f"\n--- {path} ---\n{body}" for path, body in self.files.items())
        text += "\nReview the draft. Confirm publishes these files on a new branch. CI may run them."
        if len(text.encode("utf-16-le")) // 2 > 4000:
            raise DraftError("Preview too long for Telegram. Ask for a smaller change.")
        return text
