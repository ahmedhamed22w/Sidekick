import pytest
from sidekick_agents import Sidekick
from sidekick_agents.llm import FakeLLM
from sidekick_agents.notifier import ConsoleNotifier
from sidekick_agents.repo import FakeRepo

REQS = """
- id: R1
  title: Login
  owner: Sara
  check:
    - file_exists: app/auth.py
    - tests_pass: tests/test_auth.py
- id: R3
  title: Borrowing
  owner: Lina
  check:
    - file_exists: app/borrow.py
    - tests_pass: tests/test_borrow.py
"""
GOOD = {
    "tests/test_borrow.py": "from app.borrow import borrow\n\ndef test_ok():\n    books = {'Dune'}\n    assert borrow(books, 'Dune') is True\n    assert borrow(books, 'Dune') is False\n",
    "app/borrow.py": "def borrow(available, book):\n    if book in available:\n        available.remove(book)\n        return True\n    return False\n",
}


@pytest.fixture
def repo():
    return FakeRepo(files={
        "requirements.yaml": REQS,
        "app/auth.py": "def login(u, p):\n    return True\n",
        "tests/test_auth.py": "from app.auth import login\n\ndef test_l():\n    assert login('a', 'b')\n",
    }, ci={"tests/test_auth.py": True})


@pytest.fixture
def make(repo):
    def _make(drafts=(), mode="assisted", approvers=(1,), run_tests=True):
        note = ConsoleNotifier(echo=False)
        sk = Sidekick(repo, note, FakeLLM(drafts), mode=mode, approvers=approvers, run_tests=run_tests)
        return sk, note
    return _make
