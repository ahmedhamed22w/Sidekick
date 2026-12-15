import asyncio
import base64
import json
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock

import pytest

from demo.try_r3 import setup, callback
from sidekick import bot
from sidekick.github_repo import blob_id
from sidekick.helper import DraftError, edit_contract, parse_draft


PATH = "app/loans/returns.py"
TEST = "tests/test_returns.py"
OLD = {PATH: "def allowed(n):\r\n    return n < 1\r\n",
       TEST: "def test_allowed():\n    assert 0 < 1\n"}
NEW = {PATH: "def allowed(n):\n    return n < 2\n",
       TEST: "from app.loans.returns import allowed\n\ndef test_allowed():\n    assert allowed(1)\n"}


def wire(service, data):
    tree = service.repo.get_git_tree.return_value
    contents = {}
    for path, source in OLD.items():
        sha = blob_id(source)
        contents[sha] = NS(content=base64.b64encode(source.encode()).decode())
        tree.tree.append(NS(path=path, sha=sha, mode="100755", type="blob", size=len(source.encode())))
    service.repo.get_git_blob.side_effect = contents.__getitem__
    data["agent"].client.chat.completions.create.return_value.choices[0].message.content = json.dumps({"files": NEW})


def prepare():
    service, data, ctx, update = setup()
    wire(service, data)
    ctx.args = [PATH + "," + TEST, "Allow one more loan"]
    return service, data, ctx, update


def review_edit():
    repo, data, ctx, update = prepare()
    asyncio.run(bot.edit_cmd(update, ctx))
    cid, review = next(iter(data["contracts"].items()))
    return repo, data, ctx, update, cid, review


def test_preview_then_approve_exact_review_once():
    repo, data, ctx, update, cid, review = review_edit()
    client = data["agent"].client.chat.completions.create
    payload = json.loads(client.call_args.kwargs["messages"][1]["content"])
    assert payload["originals"] == OLD and payload["behavior"] == "Allow one more loan"
    msg = update.message.reply_text.return_value
    diff = msg.edit_text.await_args
    assert diff.kwargs["parse_mode"] == "HTML"
    for part in ("--- a/" + PATH, "+++ b/" + TEST, "-    return n &lt; 1", "+    return n &lt; 2"):
        assert part in diff.args[0]
    confirm = msg.edit_text.return_value.reply_text.return_value.edit_text.await_args
    assert confirm.kwargs["reply_markup"].inline_keyboard[0][0].callback_data == "confirm:" + cid
    repo.repo.create_git_tree.assert_not_called()
    with pytest.raises(TypeError):
        review.files[PATH] = "changed"
    asyncio.run(bot.decision_cb(callback(cid, user=3), ctx))
    assert not repo.published
    ctx.job_queue = Mock()
    asyncio.run(bot.decision_cb(callback(cid), ctx))
    asyncio.run(bot.decision_cb(callback(cid), ctx))
    assert repo.published == {PATH: NEW[PATH].replace("\n", "\r\n"), TEST: NEW[TEST]}
    assert repo.refs["main"] == "a"*40
    assert review.contract.branch.startswith("sidekick/edit-")
    assert all(e._identity["mode"] == "100755" for e in repo.repo.create_git_tree.call_args.args[0])
    repo.repo.create_git_ref.assert_called_once()
    client.assert_called_once()
    assert ctx.job_queue.run_repeating.call_args.kwargs["data"]["sha"] == "c"*40


@pytest.mark.parametrize("scenario", ["reject", "head", "blob", "missing", "symlink", "dry", "mode"])
def test_edit_no_publication(scenario):
    repo, data, ctx, _, cid, review = review_edit()
    tree = repo.repo.get_git_tree.return_value.tree
    if scenario == "head":
        repo.refs["main"] = "e"*40
    elif scenario == "blob":
        tree[0].sha = "d"*40
    elif scenario == "missing":
        tree.pop()
    elif scenario == "symlink":
        tree[0].mode = "120000"
    elif scenario == "dry":
        data["preview_only"] = True
    elif scenario == "mode":
        data["cfg"].mode = "warn_only"
    asyncio.run(bot.decision_cb(callback(cid, "reject" if scenario == "reject" else "confirm"), ctx))
    repo.repo.create_git_tree.assert_not_called()
    repo.repo.create_git_ref.assert_not_called()
    assert review.contract.status != "published"


@pytest.mark.parametrize("case", ["missing", "symlink", "large", "denied", "warn", "secret", "path"])
def test_invalid_scope_stops_before_model(case):
    repo, data, ctx, update = prepare()
    entry = repo.repo.get_git_tree.return_value.tree[0]
    if case == "missing":
        entry.path = "app/other.py"
    elif case == "symlink":
        entry.mode = "120000"
    elif case == "large":
        entry.size = 15000
    elif case == "denied":
        data["cfg"].approver_ids = {2}
    elif case == "warn":
        data["cfg"].mode = "warn_only"
    elif case == "secret":
        ctx.args[1] = "gsk_" + "a"*25
    else:
        ctx.args[0] = "app/../../secrets.py"
    asyncio.run(bot.edit_cmd(update, ctx))
    data["agent"].client.chat.completions.create.assert_not_called()
    assert not data["contracts"]


def test_preview_mode_no_buttons_or_pending_draft():
    repo, data, ctx, update = prepare()
    data["preview_only"] = True
    asyncio.run(bot.edit_cmd(update, ctx))
    msg = update.message.reply_text.return_value.edit_text.await_args
    assert "Preview only" in msg.args[0] and not msg.kwargs.get("reply_markup")
    assert not data["contracts"]
    repo.repo.create_git_ref.assert_not_called()


def test_edit_limit_counts_only_changes_and_rejects_noop():
    contract = edit_contract([PATH])
    source = "n = 1\n"*90
    def parse(body):
        return parse_draft(json.dumps({"files": {PATH: body}}), contract, {PATH: source})
    assert parse(source + "n = 2\n")[PATH].endswith("n = 2\n")
    with pytest.raises(DraftError, match="No changes"):
        parse(source)
    with pytest.raises(DraftError, match="limit"):
        parse("n = 2\n")


def test_ci_ignores_unrelated_runs_then_reports_exact_sha():
    service, data, ctx, _ = setup()
    sha = "c"*40
    branch = "sidekick/edit-test"
    ctx.job = NS(data=dict(branch=branch, sha=sha, attempts=0), schedule_removal=Mock())
    ctx.bot = AsyncMock()
    runs = service.repo.get_workflow_runs
    runs.return_value = [NS(head_sha="d"*40, head_branch=branch, status="completed")]
    asyncio.run(bot.check_ci(ctx))
    ctx.bot.send_message.assert_not_awaited()
    runs.return_value.append(NS(name="ci", head_sha=sha, head_branch=branch, status="completed", conclusion="failure"))
    asyncio.run(bot.check_ci(ctx))
    runs.assert_called_with(branch=branch, head_sha=sha, event="push")
    assert "ci: failure" in ctx.bot.send_message.await_args.args[1]
    ctx.job.schedule_removal.assert_called_once()
