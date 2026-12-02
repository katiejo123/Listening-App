"""Who is talking? Voice matching with a small local model (sherpa-onnx, CPU). Voiceprints are stored only in the
local database and are never sent anywhere. Also decides when the kitchen has guests in it."""
from __future__ import annotations

import collections
import logging
import re
import time
import urllib.request

import numpy as np

from .config import NAME_RE, data_path

log = logging.getLogger("kitchen.speakers")

SR = 16000
MAX_SAMPLES_PER_PERSON = 60


def _unit(v: np.ndarray) -> np.ndarray:
    return v / (np.linalg.norm(v) + 1e-9)


def ensure_model(cfg: dict):
    s = cfg["speakers"]
    path = data_path(cfg, "models", s["model_file"])
    if path.exists():
        return path
    path.parent.mkdir(parents=True, exist_ok=True)
    log.info("downloading speaker model (about 26 MB)")
    tmp = str(path) + ".part"
    urllib.request.urlretrieve(s["model_url"], tmp)
    import os

    os.replace(tmp, path)
    return path


class SpeakerID:
    def __init__(self, cfg: dict, con, embed_fn=None):
        self.cfg, self.s = cfg, cfg["speakers"]
        self._embed_fn = embed_fn
        self._ex = None
        self.centroids: dict[str, np.ndarray] = {}
        self._loaded = 0.0
        self.reload(con)

    @property
    def names(self) -> list[str]:
        return sorted(self.centroids)

    def reload(self, con) -> None:
        by: dict[str, list[np.ndarray]] = collections.defaultdict(list)
        for r in con.execute("SELECT name, embedding FROM voices"):
            by[r["name"]].append(np.frombuffer(r["embedding"], dtype=np.float32))
        self.centroids = {n: _unit(np.mean(v, axis=0)) for n, v in by.items()}
        self._loaded = time.time()

    def maybe_reload(self, con, every: float = 60.0) -> None:
        """Pick up new enrollments without restarting the listener."""
        if time.time() - self._loaded > every:
            self.reload(con)

    def embed(self, audio: np.ndarray) -> np.ndarray:
        if self._embed_fn is not None:
            return _unit(np.asarray(self._embed_fn(audio), dtype=np.float32))
        if self._ex is None:
            import sherpa_onnx

            model = ensure_model(self.cfg)
            self._ex = sherpa_onnx.SpeakerEmbeddingExtractor(
                sherpa_onnx.SpeakerEmbeddingExtractorConfig(model=str(model), num_threads=2, debug=False, provider="cpu")
            )
        stream = self._ex.create_stream()
        stream.accept_waveform(sample_rate=SR, waveform=audio.astype(np.float32))
        stream.input_finished()
        return _unit(np.array(self._ex.compute(stream), dtype=np.float32))

    def identify(self, audio: np.ndarray) -> str | None:
        """A household name, 'guest' (clearly nobody enrolled), 'uncertain', or None (nobody enrolled / too short)."""
        if not self.centroids or len(audio) < self.s["min_seconds"] * SR:
            return None
        e = self.embed(audio)
        ranked = sorted(((float(e @ c), n) for n, c in self.centroids.items()), reverse=True)
        s1, n1 = ranked[0]
        s2 = ranked[1][0] if len(ranked) > 1 else -1.0
        if s1 >= self.s["match_threshold"] and (s1 - s2) >= self.s["margin"]:
            return n1
        if s1 <= self.s["reject_threshold"]:
            return "guest"
        return "uncertain"


class GuestTracker:
    """Decides whether a clip may be stored. Pure logic so it can be tested without audio."""

    def __init__(self, s: dict):
        self.s = s
        self.hits: collections.deque[float] = collections.deque()
        self.until = 0.0

    def observe(self, who: str | None, now: float) -> tuple[bool, float | None]:
        """Returns (store_this_clip, purge_since). purge_since is set once, when a guest session starts: the
        lead-in text from just before it is deleted too."""
        mode = self.s["guests"]
        purge = None
        if who == "guest":
            self.hits.append(now)
            while self.hits and now - self.hits[0] > self.s["guest_window_s"]:
                self.hits.popleft()
            if mode == "silent" and len(self.hits) >= self.s["guest_trigger"]:
                if now >= self.until:
                    purge = now - self.s["guest_window_s"]
                self.until = now + self.s["guest_cooldown_s"]
        in_session = mode == "silent" and now < self.until
        if who == "guest":
            return (mode == "label"), purge
        return (not in_session), purge


def gate(who: str | None, tv_audible: bool, tv_mode: str, tracker: GuestTracker, now: float):
    """Should this clip be stored? While a TV is audible, any voice that is not an enrolled household member is
    treated as the TV: it is dropped and does not count toward starting a guest session."""
    if tv_audible and tv_mode == "drop_unknown" and who in (None, "guest", "uncertain"):
        return False, None
    return tracker.observe(who, now)


def valid_name(name: str) -> str:
    if not re.fullmatch(NAME_RE, name):
        raise ValueError("Use a first name: letters, digits, - or _ (max 20), starting with a letter.")
    return name


def add_voice(con, name: str, embeddings: list[np.ndarray], now: float | None = None) -> None:
    now = now if now is not None else time.time()
    for e in embeddings:
        con.execute("INSERT INTO voices(name,embedding,created) VALUES(?,?,?)",
                    (name, np.asarray(e, dtype=np.float32).tobytes(), now))
    con.execute(  # keep the newest samples only
        "DELETE FROM voices WHERE name=? AND id NOT IN (SELECT id FROM voices WHERE name=? ORDER BY id DESC LIMIT ?)",
        (name, name, MAX_SAMPLES_PER_PERSON),
    )
    con.commit()


def delete_voice(con, name: str) -> int:
    cur = con.execute("DELETE FROM voices WHERE LOWER(name)=LOWER(?)", (name,))
    con.commit()
    return cur.rowcount


def load_samples(con) -> dict[str, np.ndarray]:
    by: dict[str, list[np.ndarray]] = collections.defaultdict(list)
    for r in con.execute("SELECT name, embedding FROM voices ORDER BY id"):
        by[r["name"]].append(np.frombuffer(r["embedding"], dtype=np.float32))
    return {n: np.vstack(v) for n, v in by.items()}


def calibrate(samples: dict[str, np.ndarray]) -> dict:
    """Measure how separable the enrolled voices are and suggest thresholds."""
    cents = {n: _unit(E.mean(axis=0)) for n, E in samples.items()}
    own: list[float] = []
    cross: list[float] = []
    for n, E in samples.items():
        for i in range(len(E)):
            rest = np.delete(E, i, axis=0)
            if len(rest):
                own.append(float(E[i] @ _unit(rest.mean(axis=0))))
        for m, c in cents.items():
            if m != n:
                cross += [float(e @ c) for e in E]
    out: dict = {"own_p10": None, "cross_p90": None, "suggested_match": None, "suggested_reject": None,
                 "separable": None}
    if own:
        out["own_p10"] = round(float(np.percentile(own, 10)), 3)
    if cross:
        out["cross_p90"] = round(float(np.percentile(cross, 90)), 3)
    if own and cross:
        out["separable"] = out["own_p10"] > out["cross_p90"]
        if out["separable"]:
            out["suggested_match"] = round((out["own_p10"] + out["cross_p90"]) / 2, 2)
            out["suggested_reject"] = round(max(0.1, out["cross_p90"] - 0.05), 2)
    elif own:
        out["suggested_match"] = round(max(0.35, out["own_p10"] - 0.05), 2)
        out["suggested_reject"] = round(max(0.1, out["suggested_match"] - 0.2), 2)
    # Enrollment is cleaner than real kitchen audio, so never suggest thresholds stricter than these caps.
    if out["suggested_match"] is not None:
        out["suggested_match"] = min(out["suggested_match"], 0.6)
        out["suggested_reject"] = min(out["suggested_reject"], 0.35)
    return out


def speech_clips(audio: np.ndarray, min_rms: float, min_seconds: float = 2.0) -> list[np.ndarray]:
    from .capture import FRAME, Segmenter

    seg = Segmenter(min_rms, hang_s=0.6, max_s=10.0, min_s=min_seconds)
    out = []
    for i in range(0, len(audio) - FRAME + 1, FRAME):
        clip = seg.feed(audio[i : i + FRAME])
        if clip is not None:
            out.append(clip)
    return out
