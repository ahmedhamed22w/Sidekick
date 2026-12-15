
import os
from dataclasses import dataclass

from dotenv import load_dotenv


@dataclass(frozen=True)
class Config:
    repo: str
    github_token: str
    telegram_token: str
    chat_id: int
    groq_api_key: str
    groq_model: str = "llama-3.3-70b-versatile"
    mode: str = "warn_only"
    branch: str = "main"
    poll_seconds: int = 120


def load() -> Config:
    load_dotenv()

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
        groq_api_key=need("GROQ_API_KEY"),
        groq_model=os.getenv(
            "GROQ_MODEL", "llama-3.3-70b-versatile"
        ).strip(),
        mode=mode,
        branch=os.getenv("BRANCH", "main").strip(),
        poll_seconds=int(os.getenv("POLL_SECONDS", "120")),
    )
