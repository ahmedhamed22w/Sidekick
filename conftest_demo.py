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
