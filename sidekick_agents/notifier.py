"""Notifier port. Only the Communication Agent uses it."""
from __future__ import annotations

import json
import urllib.request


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
        body = {"chat_id": self.chat_id, "text": text[:4000]}
        if buttons:
            body["reply_markup"] = {"inline_keyboard": [[{"text": l, "callback_data": d} for l, d in buttons]]}
        req = urllib.request.Request(self.url, json.dumps(body).encode(), {"Content-Type": "application/json"})
        urllib.request.urlopen(req, timeout=10).read()
