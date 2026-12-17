"""Level 3: Sidekick against the real library-demo repo, real Telegram, real Groq.

Run:  python run_real.py
Reads settings from .env (never commit it). Warn-only by default.
Talk to it in plain words in the team chat (mention it or reply to it):
  "what's missing?"   "can you write R4? it should ..."   "confirm"
Shortcuts still work:  /status  /propose R3 <what it should do>  /whoami
"""
import json
import os
import sys
import threading
import time
import urllib.parse
import urllib.request


def load_env(path=".env"):
    if os.path.exists(path):
        for line in open(path, encoding="utf-8"):
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                # The file wins: VS Code injects .env once at launch and a debug restart
                # reuses those old values, so edits to .env would otherwise be ignored.
                os.environ[k.strip()] = v.strip().strip('"').strip("'")


load_env()
need = ["GITHUB_TOKEN", "TELEGRAM_TOKEN", "TELEGRAM_CHAT_ID", "REPO"]
mode = os.environ.get("MODE", "warn_only")
if mode == "assisted":
    need += ["GROQ_API_KEY"]
missing = [k for k in need if not os.environ.get(k)]
if missing:
    sys.exit(f"Missing in .env: {', '.join(missing)}")

from sidekick_agents import Sidekick                     # noqa: E402
from sidekick_agents.llm import GroqLLM                  # noqa: E402
from sidekick_agents.notifier import TelegramNotifier    # noqa: E402
from sidekick_agents.repo import GitHubRepo              # noqa: E402

TOKEN = os.environ["TELEGRAM_TOKEN"].strip()
CHAT = str(os.environ["TELEGRAM_CHAT_ID"]).strip()
API = f"https://api.telegram.org/bot{TOKEN}"
approvers = [int(x) for x in os.environ.get("TELEGRAM_APPROVER_IDS", "").split(",") if x.strip()]
POLL_SECONDS = int(os.environ.get("POLL_SECONDS", "30"))
# Post the status again every REMINDER_HOURS while a requirement is not met (0 = off).
REMINDER_HOURS = float(os.environ.get("REMINDER_HOURS", "4") or 0)

llm = GroqLLM(os.environ["GROQ_API_KEY"], os.environ.get("GROQ_MODEL", "openai/gpt-oss-20b")) \
    if mode == "assisted" else None
sk = Sidekick(GitHubRepo(os.environ["GITHUB_TOKEN"], os.environ["REPO"]),
              TelegramNotifier(TOKEN, CHAT), llm, mode=mode, approvers=approvers,
              reminder_hours=REMINDER_HOURS)


def tg(method, **params):
    data = urllib.parse.urlencode({k: v for k, v in params.items() if v is not None}).encode()
    with urllib.request.urlopen(urllib.request.Request(f"{API}/{method}", data), timeout=60) as r:
        return json.loads(r.read())


def ticker():
    while True:
        try:
            sk.tick()
        except Exception as e:                       # keep running, report in the console only
            print("tick failed:", type(e).__name__, e)
        time.sleep(POLL_SECONDS)


ME = {}   # filled from getMe: the bot's id and username


def addressed(msg):
    """In a group, only answer when mentioned or replied to, so we never talk over the team."""
    text = msg.get("text") or ""
    if msg.get("chat", {}).get("type") == "private":
        return True
    if f"@{ME['username']}".lower() in text.lower():
        return True
    return (msg.get("reply_to_message") or {}).get("from", {}).get("id") == ME["id"]


def handle(update):
    cb = update.get("callback_query")
    if cb:
        if str(cb["message"]["chat"]["id"]) == CHAT:
            sk.handle_callback(cb["data"], cb["from"]["id"])
        tg("answerCallbackQuery", callback_query_id=cb["id"])
        return
    msg = update.get("message") or {}
    text = (msg.get("text") or "").strip()
    if not text or str(msg.get("chat", {}).get("id")) != CHAT:
        return
    uid = msg["from"]["id"]
    if text.startswith("/"):                        # commands still work as shortcuts
        cmd, _, rest = text.partition(" ")
        cmd = cmd.split("@")[0].lower()
        if cmd in ("/status", "/gaps"):
            sk.handle_text("status", uid)
        elif cmd == "/propose":
            parts = rest.strip().split(None, 1)
            req = parts[0].rstrip(":,.").upper() if parts else ""
            what = parts[1] if len(parts) > 1 else ""
            if not req or not what:
                sk.comm.say("Usage: /propose R3 <what it should do>. Or just ask me in plain words.")
            else:
                sk.propose(req, what.strip(), uid)
        elif cmd == "/whoami":
            sk.comm.say(f"Your Telegram ID is {uid}")
        return
    if addressed(msg):                              # plain words, no command needed
        sk.handle_text(text.replace(f"@{ME['username']}", "").strip(), uid,
                       (msg.get("from") or {}).get("first_name", ""))


def main():
    me = tg("getMe")["result"]
    ME.update(id=me["id"], username=me["username"])
    sk.start()
    threading.Thread(target=ticker, daemon=True).start()
    print(f"Sidekick running: mode={mode}, repo={os.environ['REPO']}, "
          f"reminder every {REMINDER_HOURS:g} h while unmet. Ctrl+C to stop.")
    offset = None
    while True:
        try:
            res = tg("getUpdates", timeout=30, offset=offset,
                     allowed_updates=json.dumps(["message", "callback_query"]))
            for u in res.get("result", []):
                offset = u["update_id"] + 1
                try:
                    handle(u)
                except Exception as e:
                    print("handler failed:", type(e).__name__, e)
        except KeyboardInterrupt:
            sk.stop()
            return
        except Exception as e:
            print("poll failed:", type(e).__name__, e)
            time.sleep(5)


if __name__ == "__main__":
    main()
