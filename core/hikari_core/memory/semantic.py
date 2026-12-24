"""Optional semantic search. Use loopback only, never the configured conversation endpoint."""

import time

import httpx
import numpy as np


class LocalEmbeddings:
    def __init__(self, model: str):
        if model not in ("embeddinggemma", "qwen3-embedding:0.6b"):
            raise ValueError("Unknown local embedding model")
        self.model = model
        self.retry = 0.0
        self.client = httpx.Client(base_url="http://127.0.0.1:11434", trust_env=False)

    def encode(self, texts: list[str], query=False) -> list[bytes]:
        if time.monotonic() < self.retry or not texts:
            return []
        try:
            response = self.client.post(
                "/api/embed",
                json={"model": self.model, "input": texts, "keep_alive": "10m"},
                timeout=0.12 if query else 15,
            )
            response.raise_for_status()
            vectors = np.asarray(response.json()["embeddings"], dtype="<f4")
            if vectors.ndim != 2 or len(vectors) != len(texts) or not 0 < vectors.shape[1] <= 4096:
                raise ValueError("Unexpected vector shape")
            if not np.isfinite(vectors).all() or np.any(np.linalg.norm(vectors, axis=1) == 0):
                raise ValueError("Invalid embedding")
            self.retry = 0
            return [v.tobytes() for v in vectors]
        except (httpx.HTTPError, ValueError, KeyError, TypeError, RuntimeError):
            self.retry = time.monotonic() + (5 if query else 60)
            return []

    def close(self):
        self.client.close()
