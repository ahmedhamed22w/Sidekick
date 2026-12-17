from sidekick_agents.monitor import CheckResult as C, load_requirements, requirement_status as rs
import pytest


def test_all_pass_is_met():
    assert rs([C("file_exists", "a", True, ""), C("tests_pass", "t", True, "")]) == "met"

def test_nothing_passes_is_missing():
    assert rs([C("file_exists", "a", False, "x"), C("tests_pass", "t", False, "x", ran=False)]) == "missing"

def test_file_present_tests_fail_is_failing():
    assert rs([C("file_exists", "a", True, ""), C("tests_pass", "t", False, "x")]) == "failing"

def test_file_present_no_test_file_is_partial():
    assert rs([C("file_exists", "a", True, ""), C("tests_pass", "t", False, "x", ran=False)]) == "partial"

def test_unknown_check_is_rejected():
    with pytest.raises(ValueError):
        load_requirements("- id: R1\n  check:\n    - magic: x\n")

def test_monitor_reports_then_stays_quiet(make):
    sk, note = make()
    sk.tick()
    assert len(note.sent) == 1 and "1 of 2" in note.sent[0][0] and "R3" in note.sent[0][0]
    sk.tick()
    assert len(note.sent) == 1          # nothing changed: no spam

def test_change_is_noticed(make, repo):
    sk, note = make()
    sk.tick()
    repo.files["app/borrow.py"] = "x = 1\n"
    repo.files["tests/test_borrow.py"] = "def test_x():\n    assert True\n"
    repo.ci["tests/test_borrow.py"] = True
    sk.tick()
    assert "All 2 requirements are met" in note.sent[-1][0]

def test_broken_tests_flip_met_to_failing(make, repo):
    sk, note = make()
    sk.tick()
    repo.ci["tests/test_auth.py"] = False
    sk.tick()
    assert "R1 is now failing" in note.sent[-1][0]


REAL = """requirements:
- id: R1
  title: Login
  owner: member-1
  check:
  - file_exists: app/login.py
  - tests_pass: tests/test_login.py
- id: R5
  title: Report
  owner: member-2
  check:
  - sections_present:
      file: docs/report.md
      sections: [Intro, Design, Testing]
"""

def test_loads_the_library_demo_format():
    reqs = load_requirements(REAL)
    assert [r["id"] for r in reqs] == ["R1", "R5"]

def test_bare_list_still_works():
    assert load_requirements("- id: R1\n  check:\n  - file_exists: a.py\n")[0]["id"] == "R1"
