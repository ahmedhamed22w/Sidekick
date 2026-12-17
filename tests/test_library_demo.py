"""Regression tests for the gaps found by running Sidekick on ahmedhamed22w/library-demo."""
import shutil
import subprocess
from types import SimpleNamespace

import pytest

from sidekick_agents import Sidekick
from sidekick_agents.intent import route
from sidekick_agents.llm import FakeLLM
from sidekick_agents.messages import ReqState
from sidekick_agents.monitor import CheckResult as C, load_requirements, requirement_status
from sidekick_agents.notifier import ConsoleNotifier
from sidekick_agents.repo import FakeRepo, LocalRepo, ci_result

# The real library-demo requirements.yaml: R4 is listed three times.
LIBRARY_DEMO = """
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
- id: R4
  title: Return workflow
  owner: Omar
  check:
    - file_exists: app/returns.py
    - tests_pass: tests/test_returns.py
- id: R4
  title: Return workflow
  owner: Omar
  check:
    - file_exists: app/returns.py
    - tests_pass: tests/test_returns.py
"""
FILES = {
    "requirements.yaml": LIBRARY_DEMO,
    "app/__init__.py": "",
    "app/auth.py": "def login(user, password):\n    return (user, password) == ('sara', 'pw')\n",
    "app/borrow.py": ("def borrow(available, book):\n    if book in available:\n"
                      "        available.remove(book)\n        return True\n    return False\n"),
    "tests/test_auth.py": "from app.auth import login\n\ndef test_login():\n    assert login('sara', 'pw')\n",
    "tests/test_borrow.py": "from app.borrow import borrow\n\ndef test_b():\n    assert borrow({'a'}, 'a')\n",
    "docs/report.md": "# Introduction\nLibrary demo project.\n\n# Design\nSmall Python app.\n",
}
RETURNS = {
    "tests/test_returns.py": ("from app.returns import give_back\n\ndef test_give_back():\n"
                              "    books = set()\n    assert give_back(books, 'Dune') is True\n"
                              "    assert give_back(books, 'Dune') is False\n"),
    "app/returns.py": ("def give_back(available, book):\n    if book in available:\n        return False\n"
                       "    available.add(book)\n    return True\n"),
}


def make(drafts=()):
    repo = FakeRepo(dict(FILES), ci={"tests/test_auth.py": True, "tests/test_borrow.py": True})
    note = ConsoleNotifier(echo=False)
    return Sidekick(repo, note, FakeLLM(drafts), mode="assisted", approvers=[1]), note, repo


def test_duplicate_requirement_is_counted_once_and_reported():
    warnings = []
    reqs = load_requirements(LIBRARY_DEMO, warnings)
    assert [r["id"] for r in reqs] == ["R1", "R3", "R5", "R4"]
    assert len(warnings) == 1 and "R4" in warnings[0]
    sk, note, _ = make()
    sk.tick()
    text = note.sent[0][0]
    assert "2 of 4 requirements met" in text
    assert text.count("- R4 ") == 1 and "R4 more than once" in text


def test_conflicting_duplicate_is_flagged():
    warnings = []
    load_requirements("- id: R1\n  check: [{file_exists: a.py}]\n- id: R1\n  check: [{file_exists: b.py}]\n",
                      warnings)
    assert "differs" in warnings[0]


def test_bad_sections_spec_is_rejected():
    with pytest.raises(ValueError):
        load_requirements("- id: R5\n  check:\n    - sections_present: docs/report.md\n")


def test_report_missing_a_heading_is_partial_not_missing():
    assert requirement_status([C("sections_present", "docs/report.md", False, "lacks Testing")]) == "partial"
    assert requirement_status([C("sections_present", "docs/report.md", False, "not found", ran=False)]) == "missing"
    sk, note, _ = make()
    sk.tick()
    assert "R5 Report [partial]" in note.sent[0][0]


def test_priority_prefers_a_requirement_sidekick_can_draft():
    states = {
        "R5": ReqState("R5", "Report", "Omar", "partial", missing_files=[]),
        "R4": ReqState("R4", "Return workflow", "Omar", "missing", missing_files=["app/returns.py"]),
    }
    intent = route("write the highest priority one", states, False, states)
    assert (intent.name, intent.req) == ("propose", "R4")


def test_asking_again_replaces_the_open_proposal_so_confirm_works():
    sk, note, repo = make([RETURNS])
    sk.tick()
    sk.handle_text("can you write the return workflow?", 1)
    first = next(iter(sk.comm.pending))
    sk.handle_text("can you write R4 please", 1)
    assert len(sk.comm.pending) == 1 and first not in sk.comm.pending
    assert any(f"replaces your earlier proposal {first}" in t for t, _ in note.sent)
    sk.handle_text("confirm", 1)
    assert "Published R4" in note.sent[-1][0]
    assert "app/returns.py" in repo.branches["sidekick/r4"]


def test_confirm_with_two_open_proposals_asks_which_one():
    sk, note, repo = make()
    repo.files["requirements.yaml"] += ("- id: R6\n  title: Search\n  owner: Lina\n  check:\n"
                                        "    - file_exists: app/search.py\n")
    sk.tick()
    sk.propose("R4", "returning puts the book back", 1)
    sk.propose("R6", "search by title", 1)
    sk.handle_text("confirm", 1)
    assert "2 open proposals" in note.sent[-1][0] and len(sk.comm.pending) == 2
    sk.handle_text("reject R6", 1)
    assert "rejected" in note.sent[-1][0] and len(sk.comm.pending) == 1


def test_agent_error_notice_says_what_went_wrong():
    sk, note, repo = make()
    repo.files["requirements.yaml"] = "- id: R1\n  check:\n    - magic: x\n"
    sk.tick()
    assert "unknown check 'magic'" in note.sent[-1][0]


def test_ci_still_running_is_not_reported_as_failing():
    def run(name, status, conclusion, t):
        return SimpleNamespace(name=name, status=status, conclusion=conclusion, completed_at=t, started_at=t)
    assert ci_result([]) is None
    assert ci_result([run("pytest", "completed", "success", 1), run("test", "in_progress", None, None)]) is None
    assert ci_result([run("pytest", "completed", "success", 1), run("test", "completed", "skipped", 1)]) is True
    assert ci_result([run("pytest", "completed", "success", 1), run("test", "completed", "failure", 1)]) is False
    # Creating a branch re-runs CI on the same commit: the earlier result still counts.
    assert ci_result([run("pytest", "queued", None, None), run("pytest", "completed", "success", 1)]) is True
    # The newest finished run wins.
    assert ci_result([run("pytest", "completed", "failure", 1), run("pytest", "completed", "success", 2)]) is True


def test_no_ci_result_yet_is_partial_not_failing():
    assert requirement_status([C("file_exists", "app/auth.py", True, ""),
                               C("tests_pass", "tests/test_auth.py", False, "no CI result yet", ran=False)]) == "partial"


@pytest.mark.skipif(shutil.which("git") is None, reason="git not installed")
def test_local_repo_end_to_end(tmp_path):
    def git(*args):
        subprocess.run(["git", "-C", str(tmp_path), *args], check=True, capture_output=True)
    git("init", "-q", "-b", "main")
    for path, text in FILES.items():
        f = tmp_path / path
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(text, encoding="utf-8")
    git("add", "-A")
    git("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "init")

    repo = LocalRepo(tmp_path)
    assert repo.base == "main" and repo.tests_pass("tests/test_auth.py") is True
    note = ConsoleNotifier(echo=False)
    sk = Sidekick(repo, note, FakeLLM([RETURNS]), mode="assisted", approvers=[1])
    sk.tick()
    sk.handle_text("can you write R4?", 1)
    sk.handle_text("confirm", 1)
    assert "Published R4" in note.sent[-1][0], note.sent[-1][0]
    assert "diff main...sidekick/r4" in note.sent[-1][0]
    assert repo.read_file("app/returns.py") is None            # base branch untouched
    assert not (tmp_path / "app" / "returns.py").exists()       # working tree untouched
    out = subprocess.run(["git", "-C", str(tmp_path), "show", "sidekick/r4:app/returns.py"],
                         capture_output=True, text=True, check=True).stdout
    assert "def give_back" in out
    with pytest.raises(RuntimeError):
        repo.publish("sidekick/x", {"app/auth.py": "x"}, "must refuse")


def test_telegram_marks_file_paths_as_code_not_links():
    from sidekick_agents.notifier import code_entities
    text = ("- R5 Report [partial] owner Omar: docs/report.md lacks section(s): Testing\n"
            "Files:\n  app/returns.py: https://github.com/o/r/blob/sidekick/r4/app/returns.py")
    ents = code_entities(text)
    spans = [text[e["offset"]:e["offset"] + e["length"]] for e in ents]
    assert spans == ["docs/report.md", "app/returns.py"]       # the path inside the URL is left alone
    emoji = "✅ " + "\U0001F600" + " app/x.py"
    e = code_entities(emoji)[0]
    assert e["offset"] == 5 and e["length"] == 8               # UTF-16 offsets, as Telegram counts


def test_reminder_every_4_hours_only_while_something_is_unmet():
    now = [1000.0]
    repo = FakeRepo(dict(FILES), ci={"tests/test_auth.py": True, "tests/test_borrow.py": True})
    note = ConsoleNotifier(echo=False)
    sk = Sidekick(repo, note, None, reminder_hours=4, clock=lambda: now[0])
    sk.tick()
    assert len(note.sent) == 1                      # first status
    now[0] += 3 * 3600
    sk.tick()
    assert len(note.sent) == 1                      # nothing changed, 3 h: quiet
    now[0] += 1 * 3600
    sk.tick()
    assert len(note.sent) == 2 and "2 of 4" in note.sent[-1][0]   # 4 h and R4/R5 unmet: reminder
    sk.tick()
    assert len(note.sent) == 2                      # once per period, not every tick
    now[0] += 4 * 3600
    sk.tick()
    assert len(note.sent) == 3

    # Everything gets done: one "all met" message on the change, then no reminders.
    repo.files.update(RETURNS)
    repo.ci["tests/test_returns.py"] = True
    repo.files["docs/report.md"] += "\n# Testing\nUnit tests.\n"
    sk.tick()
    assert "All 4 requirements are met" in note.sent[-1][0]
    sent = len(note.sent)
    for _ in range(3):
        now[0] += 4 * 3600
        sk.tick()
    assert len(note.sent) == sent


def test_reminder_is_off_by_default():
    now = [0.0]
    repo = FakeRepo(dict(FILES), ci={"tests/test_auth.py": True, "tests/test_borrow.py": True})
    note = ConsoleNotifier(echo=False)
    sk = Sidekick(repo, note, None, clock=lambda: now[0])
    sk.tick()
    now[0] += 100 * 3600
    sk.tick()
    assert len(note.sent) == 1


def test_time_and_model_questions_are_answered_by_the_model_with_real_context():
    import json
    from datetime import datetime
    llm = FakeLLM(replies=["status reword", "It's 19:42 right now, Ahmed.",
                           "I run on openai/gpt-oss-20b through Groq."])
    llm.model = "openai/gpt-oss-20b"
    repo = FakeRepo(dict(FILES), ci={"tests/test_auth.py": True, "tests/test_borrow.py": True})
    note = ConsoleNotifier(echo=False)
    when = datetime(2026, 12, 17, 19, 42).timestamp()
    sk = Sidekick(repo, note, llm, mode="assisted", clock=lambda: when)
    sk.tick()
    sk.handle_text("wt is the time", 1, "Ahmed")
    ctx = json.loads(llm.chat_calls[-1][1])["context"]
    assert "19:42" in ctx and "openai/gpt-oss-20b" in ctx and "Asked by: Ahmed" in ctx
    assert note.sent[-1][0] == "It's 19:42 right now, Ahmed."          # the model's own words
    sk.handle_text("ai model ?", 1, "Ahmed")
    assert note.sent[-1][0] == "I run on openai/gpt-oss-20b through Groq."
    history = json.loads(llm.chat_calls[-1][1])["recent_chat"]
    assert history == ["Ahmed: wt is the time", "Sidekick: It's 19:42 right now, Ahmed."]


def test_chat_gets_who_asked_and_strips_markdown():
    import json
    llm = FakeLLM(replies=["status reword", "Hi Ahmed, I'm Sidekick, the team's bot for `docs/report.md` checks."])
    repo = FakeRepo(dict(FILES), ci={"tests/test_auth.py": True, "tests/test_borrow.py": True})
    note = ConsoleNotifier(echo=False)
    sk = Sidekick(repo, note, llm, mode="assisted")
    sk.tick()
    sk.handle_text("who are you?", 1, "Ahmed")
    payload = json.loads(llm.chat_calls[-1][1])
    assert "Asked by: Ahmed" in payload["context"] and payload["message"] == "who are you?"
    assert note.sent[-1][0] == "Hi Ahmed, I'm Sidekick, the team's bot for docs/report.md checks."


def test_rejected_chat_reply_is_retried_with_the_reason():
    import json
    llm = FakeLLM(replies=["status reword", "The deadline is 3 May.", "I don't know the deadline, sorry."])
    repo = FakeRepo(dict(FILES), ci={"tests/test_auth.py": True, "tests/test_borrow.py": True})
    note = ConsoleNotifier(echo=False)
    sk = Sidekick(repo, note, llm, mode="assisted", clock=lambda: 1797529320.0)
    sk.tick()
    sk.handle_text("when is the deadline?", 1, "Ahmed")
    assert "problem_with_your_last_reply" in json.loads(llm.chat_calls[-1][1])
    assert note.sent[-1][0] == "I don't know the deadline, sorry."


def test_a_question_about_next_steps_is_not_turned_into_a_proposal():
    states = {"R4": ReqState("R4", "Return workflow", "Omar", "missing", missing_files=["app/returns.py"]),
              "R5": ReqState("R5", "Report", "Omar", "partial")}
    assert route("what should i do next?", states, False, states).name == "chat"
    assert route("do the next one please", states, False, states).name == "propose"


def test_a_question_about_one_requirement_gets_an_answer_not_the_full_report():
    import json
    llm = FakeLLM(replies=["status reword", "Not yet, Ahmed: R5's report still needs its Testing section."])
    repo = FakeRepo(dict(FILES), ci={"tests/test_auth.py": True, "tests/test_borrow.py": True})
    note = ConsoleNotifier(echo=False)
    sk = Sidekick(repo, note, llm, mode="assisted")
    sk.tick()
    n = len(note.sent)
    sk.handle_text("is R5 done?", 1, "Ahmed")
    assert [t for t, _ in note.sent[n:]] == ["Not yet, Ahmed: R5's report still needs its Testing section."]
    assert json.loads(llm.chat_calls[-1][1])["message"] == "is R5 done?"
    sk.handle_text("status", 1, "Ahmed")                       # the /status command: full report
    assert "2 of 4 requirements met" in note.sent[-1][0]
