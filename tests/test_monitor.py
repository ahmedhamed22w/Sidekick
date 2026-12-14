import pytest

from sidekick.monitor import Check, evaluate, requirement_status, run_check


class FakeRepo:
    def __init__(self, files, ci=True):
        self.files, self.ci = files, ci

    def read_text(self, path):
        return self.files.get(path)

    def ci_passed(self):
        return self.ci


def chk(kind, passed):
    return Check(kind, "x", passed, "")


def test_status_met():
    assert requirement_status([chk("file_exists", True), chk("tests_pass", True)]) == "met"


def test_status_missing():
    assert requirement_status([chk("file_exists", False), chk("tests_pass", False)]) == "missing"


def test_status_partial():
    assert requirement_status([chk("file_exists", True), chk("file_exists", False)]) == "partial"


def test_status_failing_when_file_exists_but_tests_fail():
    assert requirement_status([chk("file_exists", True), chk("tests_pass", False)]) == "failing"


def test_file_exists():
    repo = FakeRepo({"a.py": "x"})
    assert run_check({"file_exists": "a.py"}, repo).passed
    assert not run_check({"file_exists": "b.py"}, repo).passed


def test_tests_pass_needs_file_and_green_ci():
    files = {"tests/test_a.py": "x"}
    assert run_check({"tests_pass": "tests/test_a.py"}, FakeRepo(files, ci=True)).passed
    assert not run_check({"tests_pass": "tests/test_a.py"}, FakeRepo(files, ci=False)).passed
    assert not run_check({"tests_pass": "tests/test_a.py"}, FakeRepo(files, ci=None)).passed
    assert not run_check({"tests_pass": "tests/test_a.py"}, FakeRepo({}, ci=True)).passed


def test_sections_present_checks_headings_only():
    doc = "# Report\n## Intro\ntext\n## design ##\n"
    spec = {"sections_present": {"file": "r.md", "sections": ["Intro", "Design", "Testing"]}}
    result = run_check(spec, FakeRepo({"r.md": doc}))
    assert not result.passed
    assert "Testing" in result.detail and "Intro" not in result.detail


def test_unknown_check_kind_raises():
    with pytest.raises(ValueError):
        run_check({"magic": "x"}, FakeRepo({}))


def test_evaluate_reads_requirements_yaml():
    yaml_text = """
requirements:
  - id: R1
    title: Login
    owner: Lina
    check:
      - file_exists: app/login.py
  - id: R3
    title: Borrowing
    owner: Sam
    check:
      - file_exists: app/borrow.py
      - tests_pass: tests/test_borrow.py
"""
    results = evaluate(FakeRepo({"requirements.yaml": yaml_text, "app/login.py": "x"}))
    assert [(r.id, r.status, r.owner) for r in results] == [
        ("R1", "met", "Lina"),
        ("R3", "missing", "Sam"),
    ]
    assert results[1].evidence == ["app/borrow.py not found", "tests/test_borrow.py not found"]


def test_evaluate_without_requirements_file_raises():
    with pytest.raises(FileNotFoundError):
        evaluate(FakeRepo({}))
