import asyncio
import json
from types import SimpleNamespace as NS

import pytest

from demo.try_r3 import EXAMPLE, callback, setup
from sidekick import bot
from sidekick.config import load
from sidekick.helper import Contract, DraftError, parse_draft


def run(awaitable):
    return asyncio.run(awaitable)


def propose():
    service, data, ctx, update = setup()
    run(bot.propose_cmd(update, ctx))
    cid, review = next(iter(data["contracts"].items()))
    return service, data, ctx, update, cid, review


def test_propose_review_and_publish_exactly_once():
    service, data, ctx, update, cid, review = propose()
    prompt = data["agent"].client.chat.completions.create.call_args.kwargs
    assert json.loads(prompt["messages"][1]["content"])["behavior"] == "Borrow each book once."
    assert len(prompt["messages"]) == 2
    assert set(json.loads(prompt["messages"][1]["content"])) == {
        "id", "title", "paths", "line_budget_total", "required_headings", "behavior"
    }
    message = update.message.reply_text.return_value.edit_text.await_args
    assert all(body in message.args[0] for body in EXAMPLE.values())
    buttons = message.kwargs["reply_markup"].inline_keyboard[0]
    assert [b.callback_data for b in buttons] == ["confirm:" + cid, "reject:" + cid]
    service.repo.create_git_tree.assert_not_called()
    service.repo.create_git_ref.assert_not_called()
    tap = callback(cid)
    run(bot.decision_cb(tap, ctx))
    assert service.published == EXAMPLE == review.files
    assert service.refs == {"main": "a" * 40, "sidekick/r3": "c" * 40}
    assert review.contract.status == "published"
    assert "/commit/" in tap.callback_query.edit_message_text.await_args.args[0]
    run(bot.decision_cb(callback(cid), ctx))
    service.repo.create_git_ref.assert_called_once()
    data["agent"].client.chat.completions.create.assert_called_once()


def test_wrong_user_or_chat_cannot_approve_reject_does_not_write():
    service, data, ctx, _, cid, review = propose()
    for change in ({"user": 41}, {"chat": 99}):
        run(bot.decision_cb(callback(cid, **change), ctx))
        assert cid in data["contracts"]
    run(bot.decision_cb(callback(cid, "reject"), ctx))
    assert review.contract.status == "rejected"
    run(bot.decision_cb(callback(cid), ctx))
    service.repo.create_git_tree.assert_not_called()
    service.repo.create_git_ref.assert_not_called()


@pytest.mark.parametrize("scenario", ["warn", "denied", "no_key", "met"])
def test_no_draft_when_disabled_or_ineligible(scenario):
    service, data, ctx, update = setup()
    agent = data["agent"]
    if scenario == "warn":
        data["cfg"].mode = "warn_only"
    elif scenario == "denied":
        data["cfg"].approver_ids = {789}
    elif scenario == "no_key":
        data["agent"] = None
    else:
        ctx.args = ["R1"]
    run(bot.propose_cmd(update, ctx))
    agent.client.chat.completions.create.assert_not_called()
    assert not data["contracts"] and not service.published


def test_existing_branch_gets_distinct_reviewed_name():
    service, data, ctx, update = setup()
    service.refs["sidekick/r3"] = "d" * 40
    run(bot.propose_cmd(update, ctx))
    cid, review = next(iter(data["contracts"].items()))
    assert review.contract.branch.startswith("sidekick/r3-")
    assert review.contract.branch in review.preview()
    run(bot.decision_cb(callback(cid), ctx))
    assert service.refs["sidekick/r3"] == "d" * 40
    assert service.refs[review.contract.branch] == "c" * 40


@pytest.mark.parametrize("scenario", ["base", "collision", "file", "parent", "truncated", "failed_commit"])
def test_no_branch_on_stale_state_or_failed_write(scenario):
    service, _, ctx, _, cid, review = propose()
    tree = service.repo.get_git_tree.return_value
    if scenario == "base":
        service.refs["main"] = "d" * 40
    elif scenario == "collision":
        service.refs["sidekick/r3"] = "f" * 40
    elif scenario == "file":
        tree.tree = [NS(path="app/borrow.py", type="blob")]
    elif scenario == "parent":
        tree.tree = [NS(path="app", type="blob")]
    elif scenario == "truncated":
        tree.truncated = True
    else:
        service.repo.create_git_commit.side_effect = RuntimeError("sensitive text")
    tap = callback(cid)
    run(bot.decision_cb(tap, ctx))
    assert review.contract.status == "failed"
    service.repo.create_git_ref.assert_not_called()
    assert "sensitive text" not in tap.callback_query.edit_message_text.await_args.args[0]


@pytest.mark.parametrize("raw", [
    "", "not json", "null", '{"files": {"app/borrow.py":"x","app/borrow.py":"y"}}',
    json.dumps({"files": {}}),
    json.dumps({"files": {**EXAMPLE, ".env": "wrong"}}),
    json.dumps({"files": {**EXAMPLE, "tests/test_borrow.py": "def test_noop(): pass"}}),
    json.dumps({"files": {**EXAMPLE, "app/borrow.py": "bad syntax []"}}),
    json.dumps({"files": {**EXAMPLE, "app/borrow.py": "a = 1\n" * 61}}),
    json.dumps({"files": {**EXAMPLE, "app/borrow.py": "  "}}),
])
def test_invalid_model_outputs_have_no_approval_button(raw):
    service, data, ctx, update = setup()
    model = data["agent"].client.chat.completions.create
    model.return_value.choices[0].message.content = raw
    run(bot.propose_cmd(update, ctx))
    assert not data["contracts"]
    assert not update.message.reply_text.return_value.edit_text.await_args.kwargs.get("reply_markup")
    service.repo.create_git_tree.assert_not_called()


@pytest.mark.parametrize("path", ["../app/x.py", ".github/workflows/ci.yml", "tests/../../bad.py", ".env"])
def test_unsafe_paths_refused_even_if_requested(path):
    with pytest.raises(DraftError):
        parse_draft(json.dumps({"files": {path: "x = 1"}}), Contract("id", "R2", "X", [path], []))


def test_report_requires_the_manifest_headings():
    _, data, ctx, update = setup()
    ctx.args = ["R5"]
    result = data["agent"].client.chat.completions.create.return_value.choices[0].message
    result.content = json.dumps({"files": {"docs/report.md": "# Intro\n## Design"}})
    run(bot.propose_cmd(update, ctx))
    assert not data["contracts"]
    result.content = json.dumps({"files": {"docs/report.md": "# Intro\n## Design\n## Testing\n"}})
    run(bot.propose_cmd(update, ctx))
    assert len(data["contracts"]) == 1


def test_monitoring_without_model_key(monkeypatch):
    monkeypatch.setattr("sidekick.config.load_dotenv", lambda path: None)
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    for key in ("REPO", "TELEGRAM_TOKEN", "GITHUB_TOKEN", "TELEGRAM_CHAT_ID"):
        monkeypatch.setenv(key, "123")
    monkeypatch.setenv("TELEGRAM_APPROVER_IDS", " 42, 81 ")
    cfg = load()
    assert cfg.groq_api_key == "" and cfg.approver_ids == {42, 81}
