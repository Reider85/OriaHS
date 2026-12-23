"""Idempotency/dedupe state for async profile updates (PS-05)."""

from datetime import datetime
from uuid import UUID as PythonUUID

from sqlalchemy import BigInteger, DateTime, Integer, Text, func
from sqlalchemy.dialects import postgresql
from sqlalchemy.orm import Mapped, mapped_column

from app.db.models.base import Base


class ProfileUpdateState(Base):
    """One row per ``search_events.id`` processed (or dead-lettered) by the worker.

    Inserted in the same transaction as the EMA profile update so redelivery
    never applies EMA twice, and the recovery scanner can skip processed rows.
    """

    __tablename__ = "profile_update_state"

    event_id: Mapped[int] = mapped_column(BigInteger(), primary_key=True, autoincrement=False)
    user_id: Mapped[PythonUUID] = mapped_column(postgresql.UUID(as_uuid=True), nullable=False)
    tenant_id: Mapped[PythonUUID] = mapped_column(postgresql.UUID(as_uuid=True), nullable=False)
    status: Mapped[str] = mapped_column(Text(), nullable=False, server_default="done")
    attempts: Mapped[int] = mapped_column(Integer(), nullable=False, server_default="0")
    processed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
