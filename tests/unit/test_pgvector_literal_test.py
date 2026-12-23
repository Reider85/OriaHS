"""Unit tests for pgvector raw-SQL binding helpers (PS-04)."""

from unittest.mock import AsyncMock
from uuid import uuid4

from app.db.queries.user_context_profiles import upsert_profile
from app.db.queries.users import update_profile_vector
from app.utils.pgvector import pgvector_literal


def test_pgvector_literal_format():
    assert pgvector_literal([0.5, 1.0, -2]) == "[0.5,1.0,-2.0]"


async def test_update_profile_vector_binds_vector_literal():
    session = AsyncMock()
    await update_profile_vector(session, uuid4(), [0.25, 0.75])

    query, params = session.execute.call_args.args
    assert "CAST(:profile AS vector)" in str(query)
    assert params["profile"] == "[0.25,0.75]"


async def test_upsert_context_profile_binds_vector_literal():
    session = AsyncMock()
    await upsert_profile(session, uuid4(), "session:abc", [0.1, 0.9])

    query, params = session.execute.call_args.args
    assert "CAST(:profile AS vector)" in str(query)
    assert params["profile"] == "[0.1,0.9]"
