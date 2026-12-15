import os
from groq import Groq

PERSONA = """You are Sidekick, the repo-watching assistant of a student dev team.
Talk like a friendly teammate in a group chat:
- Short replies, 1 to 3 sentences, casual and a bit witty.
- Plain text only. No markdown, no bullet lists, at most one emoji.
- Match the user's mood: joke back, encourage, or get serious when something broke.
- Never invent facts about the repo, CI, branches or requirements.
  For real status, tell them to use /status, /gaps or /propose.
- If you don't know something, say so in a human way."""

_client = None
_history = {}  # chat_id -> last messages


def _get_client():
    global _client
    if _client is None:
        _client = Groq(api_key=os.environ["GROQ_API_KEY"])
    return _client


def reply(chat_id, name, text):
    hist = _history.setdefault(chat_id, [])
    hist.append({"role": "user", "content": f"{name}: {text}"})
    del hist[:-10]  # keep only the last 10 messages
    try:
        out = _get_client().chat.completions.create(
            model=os.getenv("GROQ_MODEL", "llama-3.3-70b-versatile"),
            messages=[{"role": "system", "content": PERSONA}] + hist,
            temperature=0.9,
            max_tokens=800,
        )
        answer = out.choices[0].message.content.strip()
    except Exception as e:
        print('GROQ ERROR:', repr(e))
        return "My brain lagged for a second. Try again?"
    hist.append({"role": "assistant", "content": answer})
    return answer
