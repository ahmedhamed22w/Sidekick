"""Offline demo: python demo.py   (no tokens, no network)"""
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
  title: Borrowing workflow
  owner: Lina
  check:
    - file_exists: app/borrow.py
    - tests_pass: tests/test_borrow.py
- id: R5
  title: Report
  owner: Omar
  check:
    - sections_present:
        file: docs/report.md
        sections: [Introduction, Design, Testing]
"""
BAD = {  # hallucinated: imports a module that does not exist
    "tests/test_borrow.py": "from app.borrow import borrow\n\ndef test_borrow():\n    assert borrow({'Dune'}, 'Dune') is True\n",
    "app/borrow.py": "from app.inventory import load_books\n\ndef borrow(available, book):\n    return book in load_books()\n",
}
GOOD = {
    "tests/test_borrow.py": (
        "from app.borrow import borrow\n\n"
        "def test_borrow_available_book():\n    books = {'Dune'}\n    assert borrow(books, 'Dune') is True\n    assert 'Dune' not in books\n\n"
        "def test_borrow_twice_fails():\n    books = {'Dune'}\n    borrow(books, 'Dune')\n    assert borrow(books, 'Dune') is False\n\n"
        "def test_unknown_title():\n    assert borrow({'Dune'}, 'Emma') is False\n"),
    "app/borrow.py": "def borrow(available, book):\n    if book in available:\n        available.remove(book)\n        return True\n    return False\n",
}

repo = FakeRepo(
    files={
        "requirements.yaml": REQS,
        "app/auth.py": "def login(u, p):\n    return (u, p) == ('sara', 'pw')\n",
        "tests/test_auth.py": "from app.auth import login\n\ndef test_login():\n    assert login('sara', 'pw')\n",
        "docs/report.md": "# Introduction\nText\n# Design\nText\n",
    },
    ci={"tests/test_auth.py": True})
llm = FakeLLM([BAD, GOOD])
sk = Sidekick(repo, ConsoleNotifier(), llm, mode="assisted", approvers=[1, 2])

print("=== 1. Monitor reads the repo, Communication warns ===")
sk.tick()
print("=== 2. R5 only lacks a section: fixing it means editing an existing file ===")
sk.propose("R5", "add Testing section", 1)
print("=== 3. Propose R3 ===")
sk.propose("R3", "borrow(available, book) removes an available title", 1)
pid = next(iter(sk.comm.pending))
print("=== 4. Another user tries to decide ===")
sk.decide(pid, True, 2)
print("=== 5. The requester confirms: Helper -> Verifier -> (retry) -> publish ===")
sk.decide(pid, True, 1)
print("Helper was told about these problems on its retry:", llm.calls[1])
print("\n=== Message trace ===")
for s, r, t in sk.bus.trace:
    print(f"{s:>13} -> {r:<13} {t}")
