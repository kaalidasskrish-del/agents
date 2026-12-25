"""Optional AI help through any OpenAI-compatible API (for example Ollama).

Advice only: nothing here can change the quality gate.
Only the requirement text and blocker messages are sent, never your source code.
"""
import json
import os
import urllib.request


def _ask(system: str, user: str):
    url = os.getenv("QA_LLM_URL")
    if not url:
        return None
    headers = {"Content-Type": "application/json"}
    if os.getenv("QA_LLM_KEY"):
        headers["Authorization"] = f"Bearer {os.environ['QA_LLM_KEY']}"
    body = {
        "model": os.getenv("QA_LLM_MODEL", "llama3.1"),
        "temperature": 0.2,
        "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
    }
    try:
        req = urllib.request.Request(url.rstrip("/") + "/chat/completions", json.dumps(body).encode(), headers)
        with urllib.request.urlopen(req, timeout=90) as resp:
            text = json.load(resp)["choices"][0]["message"]["content"]
        return json.loads(text[text.index("["): text.rindex("]") + 1])
    except Exception:  # AI is optional: any failure falls back to the built-in rules
        return None


def scenarios(requirement: str):
    items = _ask(
        "You are a senior test designer. Reply with only a JSON array of 6 to 10 objects with keys "
        "type (Happy Path, Negative, Boundary, Security, Accessibility or Recovery) and title. "
        "Each title must be specific to the requirement and state the expected result.",
        requirement,
    )
    good = [i for i in items or [] if isinstance(i, dict) and i.get("type") and i.get("title")]
    return [{"id": f"TS-{n:02d}", "type": str(i["type"]), "title": str(i["title"])} for n, i in enumerate(good, 1)]


def advice(blockers: list[str]):
    items = _ask(
        "You help a developer unblock a release. Reply with only a JSON array of short strings, "
        "one practical next step per problem. Do not invent file names.",
        "\n".join(blockers),
    )
    return [str(i) for i in items or []]
