"""Notifier port. Only the Communication Agent uses it."""
from __future__ import annotations

import json
import re
import urllib.request

# ".md" and ".py" are real web domains, so Telegram turns "docs/report.md" into a link
# to an unrelated website. Marking file paths as code stops that.
FILE_PATH = re.compile(r"(?<![\w./:-])(?:[\w.-]+/)*[\w-]+\.(?:py|md|yaml|yml|txt|ini|cfg|toml|json)\b")
URL_SPAN = re.compile(r"https?://\S+")


def _utf16(s):
    return len(s.encode("utf-16-le")) // 2


def code_entities(text):
    """Telegram 'code' entities for file paths outside real URLs (offsets in UTF-16 units)."""
    urls = [m.span() for m in URL_SPAN.finditer(text)]
    out = []
    for m in FILE_PATH.finditer(text):
        if any(a <= m.start() < b for a, b in urls):
            continue
        out.append({"type": "code", "offset": _utf16(text[:m.start()]), "length": _utf16(m.group())})
    return out


class ConsoleNotifier:
    def __init__(self, echo=True):
        self.sent = []
        self.echo = echo

    def send(self, text, buttons=None):
        self.sent.append((text, buttons))
        if self.echo:
            print(text + (f"\n   [buttons: {', '.join(b[0] for b in buttons)}]" if buttons else "") + "\n")


class TelegramNotifier:
    """Plain HTTPS call to the Bot API. Button taps arrive as callback_data
    'confirm:<id>' / 'reject:<id>'; feed them to Sidekick.handle_callback()."""

    def __init__(self, token, chat_id):
        self.url = f"https://api.telegram.org/bot{token}/sendMessage"
        self.chat_id = chat_id

    def send(self, text, buttons=None):
        text = text[:4000]
        body = {"chat_id": self.chat_id, "text": text,
                "link_preview_options": {"is_disabled": True}}
        entities = code_entities(text)
        if entities:
            body["entities"] = entities
        if buttons:
            body["reply_markup"] = {"inline_keyboard": [[{"text": l, "callback_data": d} for l, d in buttons]]}
        req = urllib.request.Request(self.url, json.dumps(body).encode(), {"Content-Type": "application/json"})
        urllib.request.urlopen(req, timeout=10).read()
