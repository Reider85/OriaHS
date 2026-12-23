"""profile_update_state table for idempotent async profile updates (PS-05).

``event_id`` references ``search_events.id`` (BIGSERIAL) and is the primary key,
so an EMA update and its dedupe marker commit atomically in one transaction.
The same table lets the recovery scanner skip click events already processed
or dead-lettered, and lets periodic cleanup bound table growth.
"""

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "014_profile_update_state"
down_revision = "013_tenant_api_keys"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "profile_update_state",
        sa.Column("event_id", sa.BigInteger(), primary_key=True, autoincrement=False),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("tenant_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("status", sa.Text(), nullable=False, server_default=sa.text("'done'")),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column(
            "processed_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
    )
    op.create_index(
        "ix_profile_update_state_processed_at", "profile_update_state", ["processed_at"]
    )


def downgrade() -> None:
    op.drop_index("ix_profile_update_state_processed_at", table_name="profile_update_state")
    op.drop_table("profile_update_state")
