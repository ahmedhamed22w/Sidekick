
from groq import Groq


SYSTEM_PROMPT = """
You are Sidekick, an AI teammate working with a software development team.

You communicate through a Telegram group.

Your responsibilities:
- Answer programming and software engineering questions.
- Explain project concepts and technical decisions.
- Help teammates understand their tasks.
- Assist with debugging and planning.
- Be concise, practical, and friendly.

You are connected to a GitHub monitoring system with separate
Monitor and Helper components.

Important rules:
- Never claim you inspected repository files unless evidence was provided.
- Never claim you changed code, branches, or GitHub settings.
- Never invent project status or test results.
- Ask for missing information when necessary.
- Actual GitHub changes require the existing approval workflow.
"""


class AIAgent:
    def __init__(self, api_key: str, model: str):
        self.client = Groq(api_key=api_key)
        self.model = model

    def reply(self, message: str, history: list[dict]) -> str:
        messages = [
            {"role": "system", "content": SYSTEM_PROMPT},
            *history,
            {"role": "user", "content": message},
        ]

        response = self.client.chat.completions.create(
            model=self.model,
            messages=messages,
            temperature=0.4,
            max_completion_tokens=1024,
        )

        return response.choices[0].message.content or (
            "I couldn't generate a response. Try again."
        )
