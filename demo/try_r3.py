"""Offline, deterministic exercise of the real Telegram handlers and publish code.

Run from the project root with: python -m demo.try_r3
The mocked model response is a fixed, human-written fixture. No API calls.
"""
import asyncio
import json
from pathlib import Path
from tempfile import mkdtemp
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock

from github import GithubException

from sidekick import bot
from sidekick.ai_agent import AIAgent
from sidekick.github_repo import GitHubRepo

EXAMPLE = {
    "app/borrow.py": """def borrow(available, book):
    if book not in available:
        return False
    available.remove(book)
    return True
""",
    "tests/test_borrow.py": """from app.borrow import borrow


def test_borrow_only_once():
    books = {"Dune", "Matilda"}
    assert borrow(books, "Dune")
    assert books == {"Matilda"}
    assert not borrow(books, "Dune")


def test_unknown_book_keeps_inventory():
    books = {"Dune"}
    assert not borrow(books, "Missing")
    assert books == {"Dune"}
""",
}


class DemoRepo(GitHubRepo):
    """Feed example requirements into the monitor. Replace PyGithub with a local double."""

    def __init__(self):
        self.branch = "main"
        self.refs = {"main": "a" * 40}
        self.repo = Mock()
        self.repo.get_branch.side_effect = self.get_branch
        self.repo.get_git_commit.return_value = NS(tree=NS(sha="b" * 40), sha=self.refs["main"])
        self.repo.get_git_tree.return_value = NS(tree=[], truncated=False)
        self.repo.create_git_commit.return_value = NS(sha="c" * 40)
        self.repo.create_git_ref.side_effect = self.create_ref
        self.published = {}

    def get_branch(self, name):
        if name not in self.refs:
            raise GithubException(404, {}, {})
        return NS(commit=NS(sha=self.refs[name]))

    def create_ref(self, ref, sha):
        name = ref.removeprefix("refs/heads/")
        if name in self.refs:
            raise GithubException(422, {}, {})
        assert sha == self.repo.create_git_commit.return_value.sha
        changes = self.repo.create_git_tree.call_args.args[0]
        self.published = {e._identity["path"]: e._identity["content"] for e in changes}
        self.refs[name] = sha

    def read_text(self, path):
        if path == "requirements.yaml":
            return Path(__file__).with_name(path).read_text(encoding="utf-8")
        return "" if path in ("app/login.py", "tests/test_login.py") else None

    def ci_passed(self):
        return True


def setup():
    service = DemoRepo()
    agent = AIAgent.__new__(AIAgent)
    agent.model = "offline"
    agent.client = Mock()
    agent.client.chat.completions.create.return_value = NS(choices=[
        NS(finish_reason="stop", message=NS(content=json.dumps({"files": EXAMPLE})))
    ])
    cfg = NS(chat_id=101, mode="assisted", repo="example/library-demo",
             branch="main", approver_ids=frozenset())
    data = dict(cfg=cfg, repo=service, contracts={}, agent=agent)
    context = NS(application=NS(bot_data=data), args=["R3", "Borrow each book once."])
    user = NS(id=42, is_bot=False)
    update = NS(message=AsyncMock(), effective_user=user)
    return service, data, context, update


def callback(cid, action="confirm", user=42, chat=101):
    q = AsyncMock()
    q.message.chat_id = chat
    q.data = f"{action}:{cid}"
    q.from_user.id = user
    return NS(callback_query=q)


async def run():
    service, data, context, update = setup()
    await bot.propose_cmd(update, context)
    preview = update.message.reply_text.return_value.edit_text.await_args.args[0]
    print("OFFLINE SIMULATION /propose R3\n" + preview)
    if service.published or len(data["contracts"]) != 1:
        raise RuntimeError("Expected a review and no writes.")
    cid = next(iter(data["contracts"]))
    await bot.decision_cb(callback(cid), context)
    if service.published != EXAMPLE or service.refs["main"] != "a" * 40:
        raise RuntimeError("The commit differs from the preview or main changed.")
    target = Path(mkdtemp(prefix="sidekick-r3-"))
    for relative, content in service.published.items():
        path = target / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    print("\nSimulated Confirm: sidekick/r3 contains both files. main is unchanged.")
    print("No external requests. The two example files are in", target)
    return target


if __name__ == "__main__":
    asyncio.run(run())
