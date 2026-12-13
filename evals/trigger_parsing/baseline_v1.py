"""v1 baseline trigger parser: one naive prompt to gpt-4.1-mini, no rules.

parse(text, chat) -> dict(is_trigger, friend, birthday, days_late). Today is fixed by chat["date"].
This is the "before" in the before/after eval; v2 (parser_v2.py) adds rules learned from v1 failures.
"""
import json, os
from pathlib import Path
from dotenv import load_dotenv
load_dotenv(Path.home() / "hack" / ".env")
from openai import OpenAI

MODEL = os.environ.get("NF_EVAL_MODEL", "gpt-4.1-mini")
_client = None

PROMPT = """Today is {today}. You read a Telegram message received by {user}.
Decide if it is a birthday trigger: a friend's birthday that {user} should act on.
Return JSON: {{"is_trigger": bool, "friend": name or null, "birthday": "YYYY-MM-DD" or null, "days_late": int or null}}"""


def llm(system: str, user: str) -> dict:
    global _client
    _client = _client or OpenAI()
    r = _client.chat.completions.create(model=MODEL, temperature=0, response_format={"type": "json_object"},
                                        messages=[{"role": "system", "content": system}, {"role": "user", "content": user}])
    out = json.loads(r.choices[0].message.content)
    out["_usage"] = {"in": r.usage.prompt_tokens, "out": r.usage.completion_tokens}
    return out


def parse(text: str, chat: dict) -> dict:
    return llm(PROMPT.format(today=chat["date"], user=chat.get("user", "Tomer")), f"Message: {text}")
