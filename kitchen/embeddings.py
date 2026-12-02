from __future__ import annotations

import numpy as np


class FastEmbedder:
    """Small local sentence embedder (ONNX, CPU). Loaded lazily on first use."""

    def __init__(self, cfg: dict):
        self.name = cfg["training"]["embedding_model"]
        self._model = None

    def __call__(self, texts: list[str]) -> np.ndarray:
        if self._model is None:
            from fastembed import TextEmbedding

            self._model = TextEmbedding(self.name)
        return np.asarray(list(self._model.embed(texts)), dtype=np.float32)


def to_blob(vec: np.ndarray) -> bytes:
    return np.asarray(vec, dtype=np.float32).tobytes()


def from_blob(blob: bytes) -> np.ndarray:
    return np.frombuffer(blob, dtype=np.float32)
