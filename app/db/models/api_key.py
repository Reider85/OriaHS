"""SQLAlchemy 2.x model for the ``api_keys`` table (PS-01).

Stores only the HMAC-SHA256 digest of an API key (``key_hash``) plus its
visible ``key_prefix`` for constant-time lookup. No plaintext key is ever
persisted or included in ``repr``.
"""

from datetime import datetime
from uuid import UUID

from sqlalchemy import Boolean, CheckConstraint, DateTime, Index, Text, text
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db.models.base import Base


class ApiKey(Base):
    """Scoped credential for tenant or admin API access."""

    __tablename__ = "api_keys"
    __table_args__ = (
        CheckConstraint("role IN ('tenant', 'admin')", name="ck_api_keys_role"),
        CheckConstraint(
            "(role = 'admin' AND tenant_id IS NULL) OR (role = 'tenant' AND tenant_id IS NOT NULL)",
            name="ck_api_keys_role_tenant",
        ),
        Index("ix_api_keys_key_hash", "key_hash", unique=True),
        Index("ix_api_keys_key_prefix", "key_prefix"),
        Index("ix_api_keys_tenant_id", "tenant_id"),
    )

    id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        primary_key=True,
        server_default=text("gen_random_uuid()"),
    )
    tenant_id: Mapped[UUID | None] = mapped_column(PG_UUID(as_uuid=True), nullable=True)
    name: Mapped[str] = mapped_column(Text(), nullable=False)
    key_prefix: Mapped[str] = mapped_column(Text(), nullable=False)
    key_hash: Mapped[str] = mapped_column(Text(), nullable=False, unique=True)
    role: Mapped[str] = mapped_column(Text(), nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean(), nullable=False, server_default="true")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default="now()",
    )
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    def __repr__(self) -> str:
        """Exclude the digest from repr so credentials cannot leak into logs."""
        return (
            f"ApiKey(id={self.id!r}, name={self.name!r}, role={self.role!r}, "
            f"tenant_id={self.tenant_id!r}, key_prefix={self.key_prefix!r}, "
            f"is_active={self.is_active!r})"
        )
