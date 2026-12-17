from sidekick_agents.contracts import build_contract
from sidekick_agents.messages import ReqState
from sidekick_agents.verifier import verify
from conftest import GOOD


def contract(files=("tests/test_borrow.py", "app/borrow.py"), max_lines=60, sections=None):
    st = ReqState("R3", "Borrowing", "Lina", "missing", missing_files=list(files), sections=sections or {})
    return build_contract(st, "borrow", 1, max_lines=max_lines)


def test_good_draft_passes_red_green(repo):
    r = verify(contract(), GOOD, repo)
    assert r.ok, r.issues
    assert any(s.startswith("red") for s in r.steps) and any(s.startswith("green") for s in r.steps)

def test_extra_file_is_rejected(repo):
    r = verify(contract(), {**GOOD, "app/extra.py": "x = 1\n"}, repo)
    assert not r.ok and "extra" in r.issues[0]

def test_missing_file_is_rejected(repo):
    r = verify(contract(), {"tests/test_borrow.py": GOOD["tests/test_borrow.py"]}, repo)
    assert not r.ok

def test_overwriting_existing_work_is_rejected(repo):
    r = verify(contract(("app/auth.py",)), {"app/auth.py": "x = 1\n"}, repo)
    assert any("overwrite" in i for i in r.issues)

def test_invented_module_is_rejected(repo):
    bad = {**GOOD, "app/borrow.py": "from app.inventory import load\n\ndef borrow(a, b):\n    return True\n"}
    assert any("invented" in i for i in verify(contract(), bad, repo).issues)

def test_invented_name_is_rejected(repo):
    bad = {**GOOD, "tests/test_borrow.py": "from app.borrow import borrow_book\n\ndef test_x():\n    assert borrow_book\n"}
    assert any("not defined there" in i for i in verify(contract(), bad, repo).issues)

def test_forbidden_import_and_call(repo):
    bad = {**GOOD, "app/borrow.py": "import subprocess\n\ndef borrow(a, b):\n    eval('1')\n    return True\n"}
    issues = " ".join(verify(contract(), bad, repo).issues)
    assert "forbidden import 'subprocess'" in issues and "forbidden call eval" in issues

def test_vacuous_tests_are_caught_by_red_step(repo):
    vac = {"tests/test_borrow.py": "def test_x():\n    assert True\n", "app/borrow.py": "def borrow(a, b):\n    return True\n"}
    r = verify(contract(), vac, repo)
    assert not r.ok and "prove nothing" in r.issues[0]

def test_failing_tests_are_caught_by_green_step(repo):
    wrong = {**GOOD, "app/borrow.py": "def borrow(a, b):\n    return False\n"}
    r = verify(contract(), wrong, repo)
    assert not r.ok and "fail with the new code" in r.issues[0]

def test_tests_without_assertions(repo):
    bad = {**GOOD, "tests/test_borrow.py": "from app.borrow import borrow\n\ndef test_x():\n    borrow({'a'}, 'a')\n"}
    assert any("no assertions" in i for i in verify(contract(), bad, repo).issues)

def test_line_budget(repo):
    assert any("too large" in i for i in verify(contract(max_lines=5), GOOD, repo).issues)

def test_docs_need_headings_and_no_false_claims(repo):
    c = contract(("docs/report.md",), sections={"docs/report.md": ["Introduction", "Testing"]})
    r = verify(c, {"docs/report.md": "# Introduction\nAll tests passed.\n"}, repo)
    text = " ".join(r.issues)
    assert "missing heading 'Testing'" in text and "claims tests passed" in text

def test_syntax_error(repo):
    assert any("syntax" in i for i in verify(contract(), {**GOOD, "app/borrow.py": "def (:\n"}, repo).issues)
