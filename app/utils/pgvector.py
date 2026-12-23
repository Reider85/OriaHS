"""Serialize vectors for pgvector columns bound through raw SQL (PS-04).

SQLAlchemy ``text()`` cannot infer the pgvector type from a Python list, so
asyncpg rejects ``list[float]`` with ``expected str, got list``. Binding a
pgvector text literal together with ``CAST(:profile AS vector)`` keeps the
driver happy without changing the async-only SQLAlchemy setup.
"""


def pgvector_literal(profile: list[float]) -> str:
    """Format a float vector as a pgvector text literal (``[0.1,0.2,...]``)."""
    return "[" + ",".join(str(float(value)) for value in profile) + "]"
