"""Stage 1, fully local: group transcript rows into chunks, drop guest context, pick what is worth a closer look."""
from __future__ import annotations

import random
import re
from dataclasses import dataclass, field

from .config import data_path

KEYWORDS = [
    r"\bwe(?:'re| are) (?:out|low|almost out)\b",
    r"\b(?:out|run(?:ning)? (?:out|low)) of\b",
    r"\bwe need\b",
    r"\bneed to (?:get|buy|pick up|order|remember|call|book|schedule|make|renew|sign|pay)\b",
    r"\bdon'?t forget\b",
    r"\bremind (?:me|us)\b",
    r"\b(?:forgot|forgetting|forget)\b",
    r"\bwish (?:i|we) had\b",
    r"\bi (?:really )?(?:want|need)\b",
    r"\bi(?:'d| would) love\b",
    r"\bwould be (?:cool|fun|nice|great)\b",
    r"\bbirthday\b|\banniversary\b|\bgift\b|\bpresent for\b",
    r"\btickets?\b|\bconcert\b|\bgame on\b|\bplay\b.*\btonight\b",
    r"\bappointment\b|\bdentist\b|\bdoctor\b|\bvet\b|\bcheck-?up\b|\bhaircut\b",
    r"\bbook(?:ing)?\b|\bschedule\b|\breservation\b|\bdeadline\b",
    r"\bgrocer(?:y|ies)\b|\bpick up\b|\bcostco\b|\btarget\b|\bstore\b",
    r"\bnext (?:week|month|weekend)\b",
    r"\bon (?:monday|tuesday|wednesday|thursday|friday|saturday|sunday)\b",
    r"\btomorrow\b|\btonight\b",
]

# Phrases that mean someone from outside the household is in the room (works even without voice enrollment).
VISITOR = [
    r"\bnice to (?:meet|see) you\b",
    r"\bgood to see you\b",
    r"\blong time no see\b",
    r"\bthanks for (?:having|inviting|hosting|coming)\b",
    r"\bmake yourself at home\b",
    r"\bcome on in\b",
    r"\bhave a seat\b",
    r"\bcan i (?:get|offer) you (?:something|anything|a)\b",
    r"\bwelcome (?:to our|to the|in)\b",
    r"\byou must be\b",
]
VISITOR_WINDOW_S = 1200  # everything within 20 minutes of one of those phrases is treated as visit context


def compile_patterns(extra: list[str] | None = None) -> list[re.Pattern]:
    pats = list(KEYWORDS) + [re.escape(k.lower()) for k in (extra or [])]
    return [re.compile(p, re.I) for p in pats]


@dataclass
class Chunk:
    row_ids: list[int]
    start: float
    end: float
    text: str  # plain text: used for filtering and embeddings, so it never contains names
    display: str = ""  # same text with "Sam: ..." speaker tags, shown to the model
    speakers: set = field(default_factory=set)
    hits: int = 0
    score: float = 0.0
    reason: str = ""


def build_chunks(rows: list[dict], gap: float = 90, max_rows: int = 14, max_chars: int = 700) -> list[Chunk]:
    """A chunk is one conversational burst: consecutive rows with no long pause."""
    chunks: list[Chunk] = []
    cur: list[dict] = []
    size = 0
    for r in sorted(rows, key=lambda r: r["ts"]):
        if cur and (r["ts"] - cur[-1]["ts"] > gap or len(cur) >= max_rows or size + len(r["text"]) > max_chars):
            chunks.append(_make(cur))
            cur, size = [], 0
        cur.append(r)
        size += len(r["text"])
    if cur:
        chunks.append(_make(cur))
    return chunks


def _make(rows: list[dict]) -> Chunk:
    plain = " ".join(r["text"].strip() for r in rows)
    speakers = {r.get("speaker") for r in rows if r.get("speaker")}
    display = plain
    if speakers:
        parts: list[str] = []
        last = object()
        for r in rows:
            sp = r.get("speaker") or "?"
            if sp != last:
                parts.append(f"{sp}: {r['text'].strip()}")
                last = sp
            else:
                parts[-1] += " " + r["text"].strip()
        display = " | ".join(parts)
    if any(r.get("tv") for r in rows):
        display = "[TV was on] " + display
    return Chunk(row_ids=[r["id"] for r in rows], start=rows[0]["ts"], end=rows[-1]["ts"], text=plain,
                 display=display, speakers=speakers)


def split_guest_context(chunks: list[Chunk], cfg: dict) -> tuple[list[Chunk], list[Chunk]]:
    """Returns (kept, dropped). Dropped = a visit is going on (visitor phrases nearby) or only guests spoke."""
    s = cfg["speakers"]
    pats = [re.compile(p, re.I) for p in VISITOR] if s["visitor_phrases"] else []
    times = [c.start for c in chunks if any(p.search(c.text) for p in pats)]
    kept, dropped = [], []
    for c in chunks:
        near = any(c.start - VISITOR_WINDOW_S <= t <= c.end + VISITOR_WINDOW_S for t in times)
        only_guests = bool(c.speakers) and c.speakers <= {"guest"}
        (dropped if near or only_guests else kept).append(c)
    return kept, dropped


class FilterScorer:
    """Wraps the locally trained relevance classifier."""

    def __init__(self, obj: dict, embedder):
        self.clf = obj["clf"]
        self.threshold = float(obj["threshold"])
        self.embedder = embedder

    def __call__(self, texts: list[str]) -> list[float]:
        if not texts:
            return []
        return list(self.clf.predict_proba(self.embedder(texts))[:, 1])


def load_scorer(cfg: dict, embedder):
    path = data_path(cfg, "filter.joblib")
    if not path.exists():
        return None
    try:
        import joblib

        return FilterScorer(joblib.load(path), embedder)
    except Exception:
        return None


def select_candidates(chunks: list[Chunk], cfg: dict, scorer=None, rng: random.Random | None = None) -> list[Chunk]:
    a = cfg["analysis"]
    rng = rng or random.Random()
    pats = compile_patterns(a.get("extra_keywords"))
    for c in chunks:
        c.hits = sum(1 for p in pats if p.search(c.text))
    if scorer is not None:
        probs = scorer([c.text for c in chunks])
        for c, p in zip(chunks, probs):
            c.score = float(p)
            if p >= scorer.threshold:
                c.reason = "model"
    else:
        for c in chunks:
            if c.hits:
                c.reason = "keyword"
    for c in chunks:
        if not c.reason and rng.random() < a["audit_rate"]:
            c.reason = "audit"
    picked = [c for c in chunks if c.reason]
    picked.sort(key=lambda c: (c.hits, c.score), reverse=True)
    picked = picked[: a["max_chunks_per_run"]]
    picked.sort(key=lambda c: c.start)
    return picked
