"""Verifier Agent: audits a draft against the confirmed contract (the TDD gate).

Static checks first, then red/green: the tests must FAIL without the new code
and PASS with it. Model output is executed only in a throwaway directory in a
subprocess with a timeout and a stripped environment. That is NOT a full
sandbox; on a server run the whole system in Docker.
"""
from __future__ import annotations

import ast
import os
import re
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

from .bus import Agent
from .messages import DraftReady, Verdict

FORBIDDEN_IMPORTS = {
    "os", "sys", "subprocess", "socket", "shutil", "requests", "urllib", "http", "ctypes",
    "pickle", "importlib", "builtins", "multiprocessing", "threading", "signal", "pathlib",
    "tempfile", "glob", "asyncio", "ssl", "ftplib", "smtplib"}
FORBIDDEN_CALLS = {"eval", "exec", "compile", "open", "__import__", "input"}
STDLIB = set(getattr(sys, "stdlib_module_names", ()))
CLAIM = re.compile(r"\b(all )?tests? (have )?(pass|passed|passing)\b", re.I)


@dataclass
class Report:
    ok: bool
    issues: list = field(default_factory=list)
    steps: list = field(default_factory=list)


def _top_names(tree):
    names = set()
    for n in tree.body:
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names.add(n.name)
        elif isinstance(n, ast.Assign):
            for t in n.targets:
                if isinstance(t, ast.Name):
                    names.add(t.id)
        elif isinstance(n, (ast.Import, ast.ImportFrom)):
            for a in n.names:
                names.add((a.asname or a.name).split(".")[0])
    return names


def verify(contract, files, repo, run_tests=True, timeout=20):
    issues, steps = [], []
    expected, got = set(contract.files), set(files)

    if got != expected:
        issues.append(f"files differ from the contract (extra: {sorted(got - expected)}, "
                      f"missing: {sorted(expected - got)})")
    else:
        steps.append("scope: exactly the confirmed files")
    if any(not isinstance(c, str) for c in files.values()):
        return Report(False, issues + ["file contents must be text"], steps)

    existing = [p for p in files if repo.file_exists(p)]
    if existing:
        issues.append(f"would overwrite existing work: {existing}")
    else:
        steps.append("no existing file is touched")

    lines = sum(len(c.splitlines()) for c in files.values())
    size = sum(len(c.encode("utf-8")) for c in files.values())
    if lines > contract.max_lines or size > contract.max_bytes:
        issues.append(f"too large: {lines} lines / {size} bytes "
                      f"(limits {contract.max_lines} / {contract.max_bytes})")
    else:
        steps.append(f"size: {lines} lines within the {contract.max_lines}-line limit")

    trees, py = {}, {p: c for p, c in files.items() if p.endswith(".py")}
    for path, src in py.items():
        try:
            trees[path] = ast.parse(src)
        except SyntaxError as e:
            issues.append(f"{path}: syntax error line {e.lineno}")
    draft_defs = {p[:-3].replace("/", "."): _top_names(t) for p, t in trees.items()}
    repo_files = set(repo.list_files()) | got

    def project_module_exists(mod):
        base = mod.replace(".", "/")
        return (base + ".py") in repo_files or any(f.startswith(base + "/") for f in repo_files)

    def names_of(mod):
        if mod in draft_defs:
            return draft_defs[mod]
        src = repo.read_file(mod.replace(".", "/") + ".py")
        if src is None:
            return None
        try:
            return _top_names(ast.parse(src))
        except SyntaxError:
            return None

    for path, tree in trees.items():
        for node in ast.walk(tree):
            mods = []
            if isinstance(node, ast.Import):
                mods = [(a.name, []) for a in node.names]
            elif isinstance(node, ast.ImportFrom):
                if node.level:
                    issues.append(f"{path}: relative imports are not allowed")
                    continue
                mods = [(node.module or "", [a.name for a in node.names])]
            for mod, names in mods:
                root = mod.split(".")[0]
                if root in FORBIDDEN_IMPORTS:
                    issues.append(f"{path}: forbidden import '{root}'")
                elif root == "pytest" or root in STDLIB:
                    continue
                elif not project_module_exists(mod):
                    issues.append(f"{path}: imports '{mod}', which is not stdlib, pytest or a project file (invented?)")
                else:
                    have = names_of(mod)
                    for n in names:
                        if n == "*" or have is None or n in have:
                            continue
                        if project_module_exists(f"{mod}.{n}"):
                            continue
                        issues.append(f"{path}: imports '{n}' from '{mod}', but it is not defined there")
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) \
                    and node.func.id in FORBIDDEN_CALLS:
                issues.append(f"{path}: forbidden call {node.func.id}()")

    tests = [p for p in trees if p.startswith("tests/")]
    for p in tests:
        funcs = [n for n in ast.walk(trees[p]) if isinstance(n, ast.FunctionDef) and n.name.startswith("test_")]
        asserts = [n for n in ast.walk(trees[p]) if isinstance(n, ast.Assert)]
        raises = [n for n in ast.walk(trees[p]) if isinstance(n, ast.Attribute) and n.attr == "raises"]
        if not funcs:
            issues.append(f"{p}: no test functions")
        elif not (asserts or raises):
            issues.append(f"{p}: tests contain no assertions")

    for path, text in files.items():
        if not path.endswith(".md"):
            continue
        if not text.strip():
            issues.append(f"{path}: empty")
        for heading in contract.sections.get(path, []):
            if not re.search(rf"(?im)^#{{1,6}}\s*{re.escape(heading)}\b", text):
                issues.append(f"{path}: missing heading '{heading}'")
        if CLAIM.search(text):
            issues.append(f"{path}: claims tests passed; nothing has been run for that claim")

    if not issues:
        steps.append("static checks: syntax, imports, names, assertions, headings")

    if not issues and run_tests and tests:
        code = [p for p in py if p not in tests]
        problems = _red_green(files, tests, code, repo, timeout)
        if problems:
            issues.extend(problems)
        else:
            if code:
                steps.append("red: the tests fail without the new code")
            steps.append("green: the tests pass with it")
    elif not run_tests and tests:
        steps.append("tests were NOT executed (run_tests=False)")
    return Report(not issues, issues, steps)


def _write(root, files):
    for p, c in files.items():
        f = Path(root) / p
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(c, encoding="utf-8")


def _pytest(root, tests, timeout):
    # The child must find pytest itself. On a server (e.g. Vercel) packages are not
    # in the interpreter's default path, so add the folder pytest was installed in.
    paths = [str(root)]
    try:
        import pytest
        paths.append(str(Path(pytest.__file__).resolve().parent.parent))
    except ImportError:
        pass
    env = {"PATH": os.environ.get("PATH", ""), "PYTHONPATH": os.pathsep.join(paths),
           "PYTHONDONTWRITEBYTECODE": "1", "SYSTEMROOT": os.environ.get("SYSTEMROOT", "")}
    try:
        p = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", *tests],
                           cwd=root, env=env, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return None, "timed out"
    return p.returncode, (p.stdout + p.stderr)[-1200:]


def _existing_context(repo, skip):
    out = {}
    for p in repo.list_files()[:200]:
        if p.endswith(".py") and p.startswith(("app/", "tests/")) and p not in skip and len(out) < 50:
            src = repo.read_file(p)
            if src is not None:
                out[p] = src
    return out


def _red_green(files, tests, code, repo, timeout):
    context = _existing_context(repo, set(files))
    if code:
        with tempfile.TemporaryDirectory() as root:
            _write(root, {**context, **{p: files[p] for p in files if p not in code}})
            rc, out = _pytest(root, tests, timeout)
            if rc == 0:
                return ["the tests pass without the new code, so they prove nothing"]
    with tempfile.TemporaryDirectory() as root:
        _write(root, {**context, **files})
        rc, out = _pytest(root, tests, timeout)
        if rc is None:
            return ["the tests timed out"]
        if rc != 0:
            return ["the tests fail with the new code:\n" + out.strip()[-600:]]
    return []


class VerifierAgent(Agent):
    name = "verifier"

    def __init__(self, bus, repo, run_tests=True):
        super().__init__(bus)
        self.repo, self.run_tests = repo, run_tests

    def on_DraftReady(self, msg: DraftReady):
        report = verify(msg.contract, msg.files, self.repo, self.run_tests)
        self.send("helper", Verdict(msg.contract, msg.files, msg.attempt,
                                    report.ok, report.issues, report.steps))
