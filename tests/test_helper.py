from sidekick.helper import propose_contract
from sidekick.monitor import Check, Result


def result(checks):
    return Result("R3", "Borrowing", "Sam", "missing", checks)


def test_contract_lists_only_new_files():
    r = result([
        Check("file_exists", "app/borrow.py", False, "app/borrow.py not found"),
        Check("tests_pass", "tests/test_borrow.py", False, "tests/test_borrow.py not found"),
    ])
    c = propose_contract(r)
    assert c.files == ["app/borrow.py", "tests/test_borrow.py"]
    assert c.buildable and c.branch == "sidekick/r3" and c.status == "proposed"


def test_edit_of_existing_file_is_not_buildable():
    r = result([
        Check("sections_present", "docs/report.md", False, "docs/report.md lacks sections: Testing"),
    ])
    c = propose_contract(r)
    assert c.needs_edit == ["docs/report.md"] and not c.buildable
