"""Two interchangeable brains: Claude (API key, no login to expire) and a local Ollama model."""
from __future__ import annotations

import json
import random
import urllib.request

from .config import data_path, get_api_key


def call_claude(cfg: dict, system: str, user: str) -> str:
    import anthropic

    key = get_api_key()
    if not key:
        raise RuntimeError("No Anthropic API key found. Run: python -m kitchen setkey")
    client = anthropic.Anthropic(api_key=key)
    msg = client.messages.create(
        model=cfg["general"]["model"],
        max_tokens=2500,
        system=system,
        messages=[{"role": "user", "content": user}],
    )
    return "".join(b.text for b in msg.content if getattr(b, "type", "") == "text")


def call_ollama(cfg: dict, system: str, user: str) -> str:
    a = cfg["analysis"]
    body = {
        "model": a["ollama_model"],
        "stream": False,
        "format": "json",
        "options": {"temperature": 0.2},
        "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
    }
    req = urllib.request.Request(
        a["ollama_url"].rstrip("/") + "/api/chat",
        data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=600) as r:
        return json.loads(r.read().decode("utf-8"))["message"]["content"]


def default_llm(cfg: dict):
    def fn(backend: str, system: str, user: str) -> str:
        return (call_claude if backend == "claude" else call_ollama)(cfg, system, user)

    return fn


def parse_json(text: str) -> dict:
    i, j = text.find("{"), text.rfind("}")
    if i < 0 or j <= i:
        raise ValueError("no JSON object in model output")
    return json.loads(text[i : j + 1])


def _rate(con, source: str, limit: int) -> tuple[float, int]:
    rows = con.execute(
        "SELECT status FROM suggestions WHERE source=? AND status IN ('accepted','dismissed','wrong') "
        "ORDER BY created DESC LIMIT ?",
        (source, limit),
    ).fetchall()
    if not rows:
        return 0.0, 0
    return sum(r["status"] == "accepted" for r in rows) / len(rows), len(rows)


def choose_backend(con, cfg: dict, rng: random.Random | None = None) -> str:
    """auto mode: Claude until the local filter exists, enough examples are labeled and people accept most
    suggestions; then the local model, with Claude still doing a share of runs as a spot-check. If the local
    model's acceptance rate slips, go back to Claude automatically."""
    a = cfg["analysis"]
    if a["backend"] in ("claude", "ollama"):
        return a["backend"]
    rng = rng or random.Random()
    if not data_path(cfg, "filter.joblib").exists():
        return "claude"
    n_train = con.execute("SELECT COUNT(*) c FROM training").fetchone()["c"]
    if n_train < cfg["training"]["min_examples"]:
        return "claude"
    claude_rate, n_claude = _rate(con, "claude", 40)
    if n_claude < 30 or claude_rate < 0.5:
        return "claude"
    local_rate, n_local = _rate(con, "local", 20)
    if n_local >= 10 and local_rate < 0.4:
        return "claude"
    if rng.random() < a["claude_audit_rate"]:
        return "claude"
    return "ollama"
