"""Offline demo of the teammate voice, plain-language chat, links and change record.
python demo_chat.py   (no tokens, no network; the model's replies are scripted)"""
from conftest_demo import GOOD, REQS
from sidekick_agents import Sidekick
from sidekick_agents.llm import FakeLLM
from sidekick_agents.notifier import ConsoleNotifier
from sidekick_agents.repo import FakeRepo

repo = FakeRepo(files={
    "requirements.yaml": REQS,
    "app/auth.py": "def login(u, p):\n    return True\n",
    "tests/test_auth.py": "from app.auth import login\n\ndef test_l():\n    assert login('a', 'b')\n"},
    ci={"tests/test_auth.py": True})
llm = FakeLLM([GOOD], replies=[
    # 1) rewrite of the first status report
    "Morning! We're at 1 of 2. R1 is done, R3 Borrowing is the gap: app/borrow.py and tests/test_borrow.py don't exist yet (Lina's).",
    # 2) a trap: the model invents R9. The checker rejects it and the plain template is sent
    "Heads up, R9 is on fire as well and app/borrow.py is missing.",
    # 3) the intro of the published message
    "All done, R3 Borrowing is on a new branch sidekick/r3 after 1 draft attempt, with app/borrow.py, tests/test_borrow.py and a change record. main is untouched."])
sk = Sidekick(repo, ConsoleNotifier(), llm, mode="assisted", approvers=[1])
print("=== The monitor notices the gap, Communication speaks like a teammate ===")
sk.tick()
print("=== Someone asks in plain words. The model tries to add an invented requirement ===")
sk.handle_text("hey, what's still missing?", 1)
print("=== A plain request (no command): this only shows a contract, nothing is written ===")
sk.handle_text("can you write R3? borrow removes an available title and returns True, else False", 1)
print("=== A plain 'confirm' ===")
sk.handle_text("confirm", 1)
print("=== Documented in the database ===")
for ch in sk.store.changes():
    print(ch["requirement"], ch["branch"], ch["compare"], ch["record"])
print("\n=== The record committed into the branch ===")
rec = next(p for p in repo.branches["sidekick/r3"] if p.startswith("docs/changes/"))
print(repo.branches["sidekick/r3"][rec])
