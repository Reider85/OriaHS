"""Deterministic CPU-only embedding stub for in-process test apps (PS-10).

Nightly CI runners have no GPU and no guaranteed Hugging Face cache. Loading
``BAAI/bge-m3`` inside an in-process ASGI test app hits HF Hub rate limits
(HTTP 429) and makes ``POST /search`` return 504 before the deadline. Patching
``EmbeddingService._encode`` keeps caching, dimension checks and metrics intact
while removing the external model download.
"""

from __future__ import annotations

import hashlib
from collections.abc import Iterator
from contextlib import contextmanager
from unittest.mock import patch

import numpy as np

from app.embedding.service import EXPECTED_DIMENSION, EmbeddingService


def deterministic_vector(text: str, dim: int = EXPECTED_DIMENSION) -> np.ndarray:
    """Produce a stable normalized vector derived from the input text."""
    digest = hashlib.sha256(text.encode("utf-8")).digest()
    seed = np.frombuffer(digest, dtype=np.uint8).astype(np.float32) / 255.0 - 0.5
    vector = np.resize(seed, dim)
    norm = float(np.linalg.norm(vector))
    return (vector / norm if norm else vector).astype(np.float32)


async def deterministic_encode(self: EmbeddingService, texts: list[str]) -> np.ndarray:
    """Replace ``EmbeddingService._encode`` with deterministic CPU vectors."""
    dim = self._config.expected_dimension or EXPECTED_DIMENSION
    return (
        np.stack([deterministic_vector(text, dim) for text in texts])
        if texts
        else np.empty((0, dim), dtype=np.float32)
    )


@contextmanager
def patch_deterministic_embeddings() -> Iterator[None]:
    """Replace bge-m3 inference with deterministic vectors for the block."""
    with patch.object(EmbeddingService, "_encode", deterministic_encode):
        yield
