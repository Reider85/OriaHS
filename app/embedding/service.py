"""Embedding Service — BAAI/bge-m3 lazy loader + batch encoder.

ARCHITECT §5.1 (model selection), §5.2 (batching), ROADMAP §3.2.3.
"""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import numpy as np

from app.config import EmbeddingConfig
from app.embedding.cache import EmbeddingCache
from app.embedding.chunking import ChunkingService, DocumentChunk
from app.embedding.exceptions import EmbeddingSkippedError
from app.observability.tracing import get_tracer, span
from app.utils.normalization import normalize_nfc

logger = logging.getLogger(__name__)
tracer = get_tracer("embedding.service")

if TYPE_CHECKING:
    from sentence_transformers import SentenceTransformer

EXPECTED_DIMENSION = 1024


@dataclass
class EmbeddedChunk:
    """A single chunk together with its embedding vector."""

    chunk: DocumentChunk
    vector: np.ndarray


@dataclass
class EmbeddedDocument:
    """Result of asymmetric document embedding."""

    strategy: str
    chunks: list[EmbeddedChunk]


class EmbeddingService:
    """Async wrapper around sentence-transformers BAAI/bge-m3.

    Model is loaded lazily on first embed_* call and protected by an
    asyncio.Lock (loading is not thread-safe). Inference runs in a thread
    pool so the event loop is never blocked.
    """

    def __init__(
        self, config: EmbeddingConfig | None = None, cache: EmbeddingCache | None = None
    ) -> None:
        self._config = config or EmbeddingConfig()
        self._cache = cache
        self._model: SentenceTransformer | None = None
        self._load_lock = asyncio.Lock()
        self._device: str | None = None

    @property
    def config(self) -> EmbeddingConfig:
        """Expose the active embedding configuration."""
        return self._config

    def _resolve_device(self) -> str:
        if self._config.device != "auto":
            return self._config.device
        try:
            import torch

            if torch.cuda.is_available():
                return "cuda"
        except ImportError:
            pass
        return "cpu"

    def _load_model(self) -> SentenceTransformer:
        # PS-13: deferred so base installs (without `embedding` extra) avoid torch.
        from sentence_transformers import SentenceTransformer

        device = self._resolve_device()
        self._device = device
        if device == "cpu":
            logger.warning("CUDA not available, running embedding model on CPU (slow)")
        t0 = time.perf_counter()

        # Use the HF model ID from config, default to model name
        hf_model = self._config.hf_model or self._config.model_name
        model = SentenceTransformer(hf_model, device=device)
        model.max_seq_length = self._config.max_length

        get_dimension = (
            getattr(model, "get_embedding_dimension", None)
            or model.get_sentence_embedding_dimension
        )
        dim = get_dimension()
        load_ms = (time.perf_counter() - t0) * 1000

        # Check expected dimension if configured
        expected_dim = self._config.expected_dimension or EXPECTED_DIMENSION
        if dim != expected_dim:
            raise RuntimeError(f"Model dimension mismatch: expected {expected_dim}, got {dim}")

        logger.info(
            "Embedding model loaded",
            extra={
                "model": self._config.model_name,
                "hf_model": hf_model,
                "device": device,
                "dim": dim,
                "load_ms": round(load_ms, 1),
            },
        )
        return model

    async def _ensure_model(self) -> SentenceTransformer:
        if self._model is not None:
            return self._model
        async with self._load_lock:
            if self._model is not None:
                return self._model
            self._model = await asyncio.to_thread(self._load_model)
            return self._model

    async def _encode(self, texts: list[str]) -> np.ndarray:
        """Run the model on a list of texts (async-safe, event-loop friendly)."""
        model = await self._ensure_model()
        embeddings = await asyncio.to_thread(
            model.encode,
            texts,
            batch_size=self._config.batch_size,
            normalize_embeddings=True,
            show_progress_bar=False,
        )
        return np.asarray(embeddings, dtype=np.float32)

    async def embed_texts(self, texts: list[str]) -> np.ndarray:
        """Encode a list of texts into normalized float32 embeddings.

        Raises EmbeddingSkippedError if computation returns partial results
        (fewer vectors than requested texts).
        """
        if not texts:
            expected_dim = self._config.expected_dimension or EXPECTED_DIMENSION
            return np.empty((0, expected_dim), dtype=np.float32)

        if self._cache is None:
            return await self._encode(texts)

        vectors = await self._cache.compute_with_cache(texts, self._config.model_name, self._encode)

        # Ensure we got the expected number of vectors
        if len(vectors) != len(texts):
            raise EmbeddingSkippedError(
                f"embedding skipped for {len(texts) - len(vectors)}/{len(texts)} texts "
                "(negative cache or invalid model output)"
            )

        return np.asarray(vectors, dtype=np.float32)

    @span(tracer, "embedding.query")
    async def embed_query(self, query: str) -> np.ndarray | None:
        """Encode a single query string (used by search channels).

        Returns None if query is cached as negative or exceeds length limit.
        """
        # Apply NFC normalization before cache lookup for consistency
        normalized_query = normalize_nfc(query)

        # Check negative cache first
        if self._cache is not None:
            if await self._cache.get_negative_cache(normalized_query, self._config.model_name):
                return None

        # Check length limit (only for queries, not documents)
        max_length = self._config.max_length or 512
        if len(normalized_query) > max_length * 2:
            if self._cache is not None:
                await self._cache.set_negative_cache(normalized_query, self._config.model_name)
            return None

        cached = None
        if self._cache is not None:
            cached = await self._cache.get_query_embedding(
                normalized_query, self._config.model_name
            )
            if cached is not None:
                return cached

        try:
            result = await self.embed_texts([normalized_query])
            vector: np.ndarray = result[0]
            if self._cache is not None:
                await self._cache.set_query_embedding(
                    normalized_query, self._config.model_name, vector
                )
            return vector
        except EmbeddingSkippedError:
            # embed_texts was skipped due to negative cache or partial results
            return None

    @span(tracer, "embedding.document")
    async def embed_document(
        self, title: str, content: str, attributes: dict[str, Any] | None = None
    ) -> EmbeddedDocument:
        """Embed a document using asymmetric chunking strategy.

        Args:
            title: Document title
            content: Document content
            attributes: Document attributes (may contain abstract)

        Returns:
            EmbeddedDocument with strategy and chunk embeddings
        """
        from app.embedding.chunking import ChunkingService
        from app.observability import metrics

        # Create chunking service with lazy tokenizer
        chunking = ChunkingService(tokenizer=None)  # Uses default lazy tokenizer

        # Plan chunking strategy
        plan = chunking.plan(title, content, attributes or {})

        # Embed all texts (batched, cache-aware)
        try:
            vectors: np.ndarray | list[np.ndarray] = await self.embed_texts(plan.embed_texts)
        except EmbeddingSkippedError as exc:
            # Document embedding was skipped due to negative cache or partial results
            raise RuntimeError(
                f"document embedding skipped for {len(plan.embed_texts)} texts "
                "(negative cache or invalid model output)"
            ) from exc

        # Apply weighted average if needed
        if plan.strategy == "weighted" and plan.weights is not None:
            # Map embeddings to section names
            section_names = ["title"]  # Always present
            if attributes and "abstract" in attributes:
                section_names.append("abstract")
            section_names.append("body")

            # Build section embeddings dict
            section_embeddings = {}
            for i, name in enumerate(section_names):
                if i < len(vectors):
                    section_embeddings[name] = vectors[i]

            # Compute weighted average
            vector = chunking.weighted_average(
                section_embeddings,
                {name: w for name, w in zip(section_names, plan.weights, strict=False) if w > 0},
            )

            # Replace all vectors with the single weighted result
            vectors = [vector] * len(plan.chunks)  # One per chunk for consistency

        # Emit metrics
        metrics.asymmetric_indexing_docs_total.labels(chunking_type=plan.strategy).inc()
        for chunk in plan.chunks:
            section_type = chunk.section_type or "none"
            metrics.asymmetric_indexing_chunks_total.labels(section_type=section_type).inc()

        # Build result
        embedded = EmbeddedDocument(
            strategy=plan.strategy,
            chunks=[
                EmbeddedChunk(chunk=chunk, vector=vector)
                for chunk, vector in zip(plan.chunks, vectors, strict=False)
            ],
        )

        return embedded

    @staticmethod
    def _finalize_vector(vector: np.ndarray, expected_dim: int) -> np.ndarray:
        """Validate shape/finiteness and L2-normalize a float32 embedding (PS-04)."""
        arr = np.asarray(vector, dtype=np.float32)
        if arr.shape != (expected_dim,):
            raise ValueError(f"Expected {expected_dim}-dim embedding, got shape {arr.shape}")
        if not np.isfinite(arr).all():
            raise ValueError("Embedding contains NaN or Inf")
        length = np.float32(np.linalg.norm(arr))
        if length <= 0 or not np.isfinite(length):
            raise ValueError("Embedding has zero or invalid norm")
        return np.asarray(arr / length, dtype=np.float32)

    @span(tracer, "embedding.document_vector")
    async def embed_document_vector(
        self, title: str, content: str, attributes: dict[str, Any] | None = None
    ) -> np.ndarray:
        """Compute a single L2-normalized float32 vector for a document (PS-04).

        Text preparation and aggregation mirror ``embed_document`` (asymmetric
        chunking + weighted section average; uniform average across chunks for
        long multi-chunk documents) or the legacy ``content`` embedding when
        asymmetric indexing is disabled. Always goes through ``embed_texts`` so
        the Redis content-hash cache is respected. Does not emit indexing
        metrics — used by the click-driven personalization path.
        """
        from app.config import settings

        expected_dim = self._config.expected_dimension or EXPECTED_DIMENSION
        attributes = attributes or {}

        if settings.feature_flags.asymmetric_indexing_enabled:
            chunking = ChunkingService()
            plan = chunking.plan(title, content, attributes)
            texts = plan.embed_texts
        else:
            chunking = None
            plan = None
            texts = [content]

        vectors = await self.embed_texts(texts)
        if len(vectors) != len(texts):
            raise RuntimeError(f"embedding returned {len(vectors)} vectors for {len(texts)} texts")
        embeddings = np.asarray(vectors, dtype=np.float32)
        if embeddings.ndim == 1:
            embeddings = embeddings.reshape(1, -1)

        if (
            plan is not None
            and chunking is not None
            and plan.strategy == "weighted"
            and plan.weights is not None
        ):
            # Same section mapping and weights as embed_document.
            section_names = ["title"]
            if "abstract" in attributes:
                section_names.append("abstract")
            section_names.append("body")
            section_embeddings = {
                name: embeddings[i] for i, name in enumerate(section_names) if i < len(embeddings)
            }
            weights = {
                name: weight
                for name, weight in zip(section_names, plan.weights, strict=False)
                if weight > 0
            }
            vector = chunking.weighted_average(section_embeddings, weights)
        elif plan is not None and chunking is not None and plan.strategy == "multi":
            # Indexing stores one vector per chunk; collapse with the same
            # weighted_average helper using equal weights (no new formula).
            names = [str(i) for i in range(len(embeddings))]
            vector = chunking.weighted_average(
                dict(zip(names, embeddings, strict=True)),
                dict.fromkeys(names, 1.0),
            )
        else:
            vector = embeddings[0]

        return self._finalize_vector(vector, expected_dim)
