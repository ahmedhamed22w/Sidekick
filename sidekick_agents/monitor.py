"""Monitor Agent: judges requirements from repository evidence with plain rules."""
from __future__ import annotations

import re
from dataclasses import dataclass

import yaml

from .bus import Agent
from .messages import GapReport, ReqState, Tick

KINDS = {"file_exists", "tests_pass", "sections_present"}


@dataclass
class CheckResult:
    kind: str
    target: str
    passed: bool
    evidence: str
    ran: bool = True   # False when the file the check needs does not exist


def requirement_status(results):
    """met | partial | missing | failing. Pure rules, no model."""
    if not results:
        return "missing"
    passed = [r for r in results if r.passed]
    if len(passed) == len(results):
        return "met"
    if not passed:
        # A document that exists but lacks headings is started work, not missing work.
        if any(r.kind == "sections_present" and r.ran for r in results):
            return "partial"
        return "missing"
    presence = [r for r in results if r.kind != "tests_pass"]
    failed_runs = [r for r in results if r.kind == "tests_pass" and r.ran and not r.passed]
    if presence and all(r.passed for r in presence) and failed_runs:
        return "failing"
    return "partial"


def load_requirements(text, warnings=None):
    """Parse requirements.yaml. A repeated id keeps its first definition; the
    repeat is reported in `warnings` (when a list is given) instead of being
    counted again, so one requirement is never reported three times."""
    data = yaml.safe_load(text) or []
    if isinstance(data, dict) and "requirements" in data:   # {"requirements": [...]} form
        data = data["requirements"] or []
    if not isinstance(data, list):
        raise ValueError("requirements.yaml must be a list (or have a top-level 'requirements:' list)")
    out, seen = [], {}
    for item in data:
        if not isinstance(item, dict) or "id" not in item or "check" not in item:
            raise ValueError("each requirement needs id and check")
        item = dict(item, id=str(item["id"]).strip().upper())
        if not item["id"]:
            raise ValueError("a requirement has an empty id")
        if not isinstance(item["check"], list) or not item["check"]:
            raise ValueError(f"{item['id']}: check must be a non-empty list")
        if item["id"] in seen:
            if warnings is not None:
                same = item == seen[item["id"]]
                warnings.append(
                    f"requirements.yaml lists {item['id']} more than once; "
                    + ("the repeat was ignored." if same else
                       "the later definition differs and was ignored, so fix the file."))
            continue
        for check in item["check"]:
            if not isinstance(check, dict) or len(check) != 1:
                raise ValueError(f"{item['id']}: each check is one key")
            kind = next(iter(check))
            if kind not in KINDS:
                raise ValueError(f"{item['id']}: unknown check {kind!r}")
            if kind == "sections_present":
                spec = check[kind]
                if not isinstance(spec, dict) or "file" not in spec or "sections" not in spec:
                    raise ValueError(f"{item['id']}: sections_present needs file and sections")
        seen[item["id"]] = item
        out.append(item)
    return out


def run_check(repo, check):
    kind, arg = next(iter(check.items()))
    if kind == "file_exists":
        ok = repo.file_exists(arg)
        return CheckResult(kind, arg, ok, "" if ok else f"{arg} not found")
    if kind == "tests_pass":
        if not repo.file_exists(arg):
            return CheckResult(kind, arg, False, f"{arg} not found", ran=False)
        result = repo.tests_pass(arg)
        if result is True:
            return CheckResult(kind, arg, True, "")
        if result is None:          # unknown is not failing: nothing has reported yet
            return CheckResult(kind, arg, False, f"{arg}: no CI result yet", ran=False)
        return CheckResult(kind, arg, False, f"{arg}: CI reports failing tests")
    path, wanted = arg["file"], arg["sections"]
    text = repo.read_file(path)
    if text is None:
        return CheckResult(kind, path, False, f"{path} not found", ran=False)
    missing = [s for s in wanted if not re.search(rf"(?im)^#{{1,6}}\s*{re.escape(s)}\b", text)]
    if missing:
        return CheckResult(kind, path, False, f"{path} lacks section(s): {', '.join(missing)}")
    return CheckResult(kind, path, True, "")


class MonitorAgent(Agent):
    name = "monitor"

    def __init__(self, bus, repo, requirements_path="requirements.yaml"):
        super().__init__(bus)
        self.repo = repo
        self.path = requirements_path
        self.last = {}
        self.warnings = []

    def evaluate(self):
        if hasattr(self.repo, "refresh"):
            self.repo.refresh()
        text = self.repo.read_file(self.path)
        if text is None:
            raise FileNotFoundError(self.path)
        states, warnings = [], []
        reqs = load_requirements(text, warnings)
        self.warnings = list(dict.fromkeys(warnings))
        for req in reqs:
            results = [run_check(self.repo, c) for c in req["check"]]
            missing, sections = [], {}
            for r in results:
                if r.kind in ("file_exists", "tests_pass") and not self.repo.file_exists(r.target):
                    if r.target not in missing:
                        missing.append(r.target)
            for c in req["check"]:
                if "sections_present" in c:
                    spec = c["sections_present"]
                    sections[spec["file"]] = list(spec["sections"])
                    if not self.repo.file_exists(spec["file"]) and spec["file"] not in missing:
                        missing.append(spec["file"])
            states.append(ReqState(
                id=str(req["id"]), title=req.get("title", ""), owner=req.get("owner", "unassigned"),
                status=requirement_status(results),
                evidence=[r.evidence for r in results if not r.passed],
                missing_files=missing, sections=sections))
        return states

    def on_Tick(self, msg: Tick):
        states = self.evaluate()
        current = {s.id: s.status for s in states}
        changed = [i for i, st in current.items() if self.last.get(i) != st]
        changed += [i for i in self.last if i not in current]     # a requirement was removed
        self.last = current
        if changed or msg.force or msg.remind:
            self.send("communication", GapReport(states, changed, force=msg.force,
                                                 warnings=list(self.warnings), remind=msg.remind))
