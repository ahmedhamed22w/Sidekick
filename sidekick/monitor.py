"""Monitor Agent: judges every requirement from repository evidence."""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Optional, Protocol

import yaml


class RepoReader(Protocol):
    def read_text(self, path: str) -> Optional[str]: ...
    def ci_passed(self) -> Optional[bool]: ...


@dataclass
class Check:
    kind: str
    target: str
    passed: bool
    detail: str
    sections: tuple[str, ...] = ()


@dataclass
class Result:
    id: str
    title: str
    owner: str
    status: str
    checks: list[Check]

    @property
    def evidence(self) -> list[str]:
        return [c.detail for c in self.checks if not c.passed]


def run_check(spec: dict, reader: RepoReader) -> Check:
    ((kind, arg),) = spec.items()

    if kind == "file_exists":
        ok = reader.read_text(arg) is not None
        return Check(kind, arg, ok, f"{arg} found" if ok else f"{arg} not found")

    if kind == "tests_pass":
        if reader.read_text(arg) is None:
            return Check(kind, arg, False, f"{arg} not found")
        ci = reader.ci_passed()
        if ci is None:
            return Check(kind, arg, False, "no CI result yet")
        return Check(kind, arg, ci, "CI passing" if ci else "CI failing")

    if kind == "sections_present":
        path = arg["file"]
        text = reader.read_text(path)
        if text is None:
            return Check(kind, path, False, f"{path} not found", tuple(arg["sections"]))
        have = {
            m.group(1).strip().lower()
            for m in re.finditer(r"^#{1,6}\s+(.+?)\s*#*\s*$", text, re.MULTILINE)
        }
        missing = [s for s in arg["sections"] if s.lower() not in have]
        if missing:
            return Check(kind, path, False, f"{path} lacks sections: {', '.join(missing)}")
        return Check(kind, path, True, f"{path} has all required sections")

    raise ValueError(f"Unknown check kind: {kind}")


def requirement_status(checks: list[Check]) -> str:
    if not checks:
        return "missing"
    files = all(c.passed for c in checks if c.kind == "file_exists")
    tests = all(c.passed for c in checks if c.kind == "tests_pass")
    if all(c.passed for c in checks):
        return "met"
    if files and not tests:
        return "failing"
    if any(c.passed for c in checks):
        return "partial"
    return "missing"


def evaluate(reader: RepoReader) -> list[Result]:
    raw = reader.read_text("requirements.yaml")
    if raw is None:
        raise FileNotFoundError("requirements.yaml not found in the repo root")
    spec = yaml.safe_load(raw) or {}
    results = []
    for req in spec.get("requirements", []):
        checks = [run_check(c, reader) for c in req.get("check", [])]
        results.append(
            Result(
                id=req["id"],
                title=req.get("title", req["id"]),
                owner=req.get("owner", "unassigned"),
                status=requirement_status(checks),
                checks=checks,
            )
        )
    return results
