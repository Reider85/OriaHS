"""Embedding service exceptions."""

from __future__ import annotations


class EmbeddingSkippedError(Exception):
    """Raised when embedding computation is skipped due to negative cache or invalid input.
    
    This occurs when:
    - Text is cached as negative (broken/invalid)
    - Text exceeds maximum length limit
    - Computation returns partial/invalid results
    """
    pass