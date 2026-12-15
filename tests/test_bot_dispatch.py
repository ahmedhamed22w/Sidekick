"""Exercise command routing and callback decoding with Telegram's real SDK offline."""
import asyncio
import json
from types import SimpleNamespace as NS
from urllib.parse import parse_qs

import httpx
import pytest
from telegram import Update

from demo.try_r3 import EXAMPLE, setup
from sidekick import bot


@pytest.mark.parametrize("editing", [False, True])
def test_group_proposal_and_confirm_over_mock_telegram(monkeypatch, editing):
    service, data, _, _ = setup()
    if editing:
        import base64
        from sidekick.github_repo import blob_id
        old = "def borrow(books, book):\n    return False\n"
        entry = NS(path="app/borrow.py", sha=blob_id(old), type="blob", mode="100644", size=len(old))
        service.repo.get_git_tree.return_value.tree = [entry]
        service.repo.get_git_blob.return_value = NS(content=base64.b64encode(old.encode()).decode())
        proposed = {entry.path: EXAMPLE[entry.path]}
        data["agent"].client.chat.completions.create.return_value.choices[0].message.content = json.dumps({"files": proposed})
    cfg = NS(telegram_token="123:offline", github_token="offline", repo="example/library-demo",
             branch="main", mode="assisted", poll_seconds=120, chat_id=-101,
             groq_api_key="offline", groq_model="example", approver_ids={42})
    monkeypatch.setattr(bot, "GitHubRepo", lambda *args: service)
    monkeypatch.setattr(bot, "AIAgent", lambda *args: data["agent"])
    user = {"id": 42, "first_name": "Tester", "is_bot": False}
    me = {"id": 123, "first_name": "Sidekick", "username": "TestSidekickBot", "is_bot": True}
    chat = {"id": cfg.chat_id, "type": "group", "title": "Demo"}
    base = {"message_id": 7, "date": 123456, "chat": chat, "from": me}
    messages = []

    async def respond(self, request, **kwargs):
        action = request.url.path.split("/")[-1]
        fields = parse_qs(request.content.decode())
        if action == "getMe":
            result = me
        elif action in ("sendMessage", "editMessageText"):
            messages.append(fields)
            result = {**base, "text": fields["text"][0]}
        elif action == "answerCallbackQuery":
            result = True
        else:
            raise AssertionError("Unexpected Telegram method: " + action)
        return httpx.Response(200, json={"ok": True, "result": result}, request=request)

    monkeypatch.setattr(httpx.AsyncClient, "send", respond)

    async def exercise():
        async with bot.build_application(cfg) as app:
            command = ("/edit" if editing else "/propose") + "@TestSidekickBot"
            target = "app/borrow.py" if editing else "R3"
            msg = {**base, "from": user, "text": f"{command} {target} Borrow each book once.",
                   "entities": [{"type": "bot_command", "offset": 0, "length": len(command)}]}
            await app.process_update(Update.de_json({"update_id": 1, "message": msg}, app.bot))
            assert not service.published
            if editing:
                assert any("--- a/app/borrow.py" in m["text"][0] for m in messages[:-1])
            draft = messages[-1]
            button = json.loads(draft["reply_markup"][0])["inline_keyboard"][0][0]
            assert button["text"] == "Confirm"
            cb = {"id": "review", "message": {**base, "text": draft["text"][0]}, "from": user,
                  "chat_instance": "local", "data": button["callback_data"]}
            await app.process_update(Update.de_json({"update_id": 2, "callback_query": cb}, app.bot))
            if editing:
                assert service.published == proposed
                assert "Created sidekick/edit-" in messages[-1]["text"][0]
            else:
                assert service.published == EXAMPLE
                assert "Created sidekick/r3 with 2 file(s)" in messages[-1]["text"][0]

    asyncio.run(exercise())
