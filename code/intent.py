"""Request-intent classification: does request_text authorize deletion?

Primary path: claude-haiku-5-5 with the prompt in prompts/intent.md (cached on disk).
Fallback path (no key / API error / --no-llm): multilingual keyword rules below.
"""
import json
import re
from pathlib import Path

PROMPT = (Path(__file__).parent / "prompts" / "intent.md").read_text()
NON_DELETION = re.compile(
    r"not a request to erase|don'?t delete|do not delete|marketing lists only|promotional emails|"
    r"stop the promotional|download my account information|portable format|copy of (the )?information|"
    r"copy of last year|invoices for my records|resetting the login|can'?t access my profile|"
    r"misspelled|out of date|change the email address|what personal information you hold", re.I)
DELETION = re.compile(
    r"delet|erase|remov|close (my|this|the) account|profile is gone|fully removed|cannot identify me|no longer need this account|suppression|eliminaci|exclus|삭제|削除|permanently", re.I)


def keyword_intent(text):
    if NON_DELETION.search(text):
        return False
    return bool(DELETION.search(text))


def classify(text, llm=None):
    """Return (is_deletion, source)."""
    if llm is not None:
        try:
            raw = llm.complete("claude-haiku-5-5", PROMPT, f"<request_text>\n{text}\n</request_text>", max_tokens=1024)  # 5.x models may think first; leave room for the answer
            data = json.loads(raw[raw.index("{"): raw.rindex("}") + 1])
            return bool(data["authorizes_deletion"]), "llm"
        except Exception as exc:
            print(f"[intent] LLM fallback to keywords: {exc}")
    return keyword_intent(text), "keywords"
