"""Keep the conversational context separate from the file generator."""
from .ai_agent import AIAgent


def reply(agent: AIAgent, history: list[dict], name: str, text: str) -> str:
    message = f"{name}: {text}"
    answer = agent.reply(message, history[-9:])
    history.extend([{"role": "user", "content": message},
                    {"role": "assistant", "content": answer}])
    del history[:-10]
    return answer
