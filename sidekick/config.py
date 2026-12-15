
import os
from pathlib import Path
from dataclasses import dataclass

from dotenv import load_dotenv


@dataclass(frozen=True)
class Config:
    repo: str
    github_token: str
    telegram_token: str
    chat_id: int
    groq_api_key: str = ""
    groq_model: str = "openai/gpt-oss-20b"
    mode: str = "warn_only"
    branch: str = "main"
    poll_seconds: int = 120
    approver_ids: frozenset[int] = frozenset()


def load() -> Config:
    load_dotenv(Path(__file__).resolve().parents[1] / '.env')

    def need(key: str) -> str:
        value = os.getenv(key, "").strip()
        if not value:
            raise SystemExit(f"Missing {key} in .env")
        return value

    mode = os.getenv("MODE", "warn_only").strip()
    if mode not in ("warn_only", "assisted"):
        raise SystemExit("MODE must be warn_only or assisted")

    return Config(
        repo=need("REPO"),
        github_token=need("GITHUB_TOKEN"),
        telegram_token=need("TELEGRAM_TOKEN"),
        chat_id=int(need("TELEGRAM_CHAT_ID")),
        groq_api_key=os.getenv("GROQ_API_KEY", "").strip(),
        approver_ids=frozenset(int(v.strip()) for v in os.getenv("TELEGRAM_APPROVER_IDS", "").split(",") if v.strip()),
        groq_model=os.getenv("GROQ_MODEL", "").strip() or "openai/gpt-oss-20b",
        mode=mode,
        branch=os.getenv("BRANCH", "main").strip(),
        poll_seconds=int(os.getenv("POLL_SECONDS", "120")),
    )
