"""Integration tests for the migration framework (PR-07).

Exercises MigrationService end-to-end against a real PostgreSQL testcontainer
(from the shared integration conftest) with Qdrant/S3 mocked out.
"""

import uuid
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from qdrant_client.http import models as qdrant_models
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config import settings
from app.db.models.document import Document
from app.db.models.embedding_model import EmbeddingModel
from app.db.models.model_migration import MigrationStatus, ModelMigration
from app.db.queries.model_migrations import (
    get_active_search_target,
    get_dual_write_targets,
)
from app.embedding.service import EmbeddingService
from app.migration import MigrationService


class _FakeS3:
    """Minimal boto3 S3 double used by snapshot uploads."""

    class exceptions:  # noqa: N801 - mirrors the boto3 shape
        BucketAlreadyOwnedByYou = RuntimeError

    def create_bucket(self, **_kwargs) -> None:
        pass

    def upload_file(self, *_args, **_kwargs) -> None:
        pass


@pytest.fixture
async def session(engine) -> AsyncSession:
    factory = async_sessionmaker(bind=engine, expire_on_commit=False)
    async with factory() as session:
        yield session


@pytest.fixture
def qdrant_client() -> AsyncMock:
    client = AsyncMock()
    client.collection_exists = AsyncMock(return_value=False)
    client.create_collection = AsyncMock()
    client.upsert = AsyncMock()
    client.upsert_points = AsyncMock()
    client.retrieve = AsyncMock(return_value=[])
    client.retrieve_points = AsyncMock(return_value=[])
    client.get_collection = AsyncMock()
    client.delete_collection = AsyncMock()
    client.create_snapshot = AsyncMock(
        return_value=SimpleNamespace(name="snap.snapshot")
    )
    client.download_snapshot = AsyncMock(return_value="/tmp/snap.snapshot")
    return client


@pytest.fixture
def embedding_service() -> AsyncMock:
    service = AsyncMock(spec=EmbeddingService)

    async def _embed_texts(texts):
        return [[0.7, 0.7, 0.7, 0.7] for _ in texts]

    service.embed_texts = AsyncMock(side_effect=_embed_texts)
    service.embed_query = AsyncMock(return_value=[0.7, 0.7, 0.7, 0.7])
    return service


@pytest.fixture
def migration_service(session, qdrant_client, embedding_service) -> MigrationService:
    return MigrationService(
        session=session,
        qdrant_client=qdrant_client,
        embedding_old=embedding_service,
        embedding_new=embedding_service,
        s3_client=_FakeS3(),
    )


def _document(index: int) -> Document:
    return Document(
        id=uuid.uuid4(),
        tenant_id=uuid.uuid4(),
        external_ref=f"migration-doc-{index}",
        title=f"Document {index}",
        content=f"migration test content {index}",
        language="en",
        tags=["migration"],
        attributes={"category": "test"},
        embedding_model="bge-m3-v1",
        embedding_rev=1,
        content_hash=f"hash-{index}",
    )


async def _seed_documents(session: AsyncSession, count: int = 6) -> list[Document]:
    documents = [_document(i) for i in range(count)]
    session.add_all(documents)
    await session.commit()
    return documents


def _points_for(documents: list[Document]) -> list[qdrant_models.PointStruct]:
    return [
        qdrant_models.PointStruct(
            id=str(doc.id),
            vector=[0.1, 0.2, 0.3, 0.4],
            payload={"content_hash": doc.content_hash},
        )
        for doc in documents
    ]


@pytest.mark.asyncio
async def test_migration_workflow(
    session, migration_service, qdrant_client, embedding_service
):
    """Test the complete init → canary → snapshot → backfill → promote flow."""
    documents = await _seed_documents(session)

    migration_id = await migration_service.init_migration(
        new_model_name="bge-m3-v2",
        new_dimension=1024,
        new_hf_model="BAAI/bge-m3-v2",
    )
    assert migration_id is not None

    migration = await session.get(ModelMigration, uuid.UUID(migration_id))
    assert migration is not None
    assert migration.status == MigrationStatus.INIT

    qdrant_client.retrieve_points.return_value = _points_for(documents)
    canary_result = await migration_service.canary_reindex(migration_id, percentage=1.0)
    assert canary_result["sample_count"] == len(documents)
    assert canary_result["passed"] is True

    migration = await session.get(ModelMigration, uuid.UUID(migration_id))
    assert migration.canary_passed is True
    assert migration.status == MigrationStatus.CANARY_PASSED

    snapshot_key = await migration_service.snapshot_qdrant(migration_id)
    assert "snapshots" in snapshot_key

    migration = await session.get(ModelMigration, uuid.UUID(migration_id))
    assert migration.snapshot_s3_key == snapshot_key

    backfill_result = await migration_service.backfill(migration_id, batch_size=3)
    assert backfill_result["processed"] == len(documents)
    assert backfill_result["total"] == len(documents)

    migration = await session.get(ModelMigration, uuid.UUID(migration_id))
    assert migration.status == MigrationStatus.BACKFILLED
    assert migration.backfill_processed == len(documents)

    await migration_service.promote(migration_id)

    old_model = await session.get(EmbeddingModel, "bge-m3-v1")
    new_model = await session.get(EmbeddingModel, "bge-m3-v2")
    assert old_model is not None and old_model.is_default is False
    assert new_model is not None and new_model.is_default is True

    migration = await session.get(ModelMigration, uuid.UUID(migration_id))
    await session.refresh(migration)
    assert migration.status == MigrationStatus.PROMOTED
    assert migration.promoted_at is not None

    targets = await get_dual_write_targets(session)
    assert targets is not None
    assert ("documents", "bge-m3-v1") in targets
    assert ("documents_v2", "bge-m3-v2") in targets

    collection, model = await get_active_search_target(session, force_refresh=True)
    assert collection == "documents_v2"
    assert model == "bge-m3-v2"

    await migration_service.rollback(migration_id, restore_snapshot=False)

    old_model = await session.get(EmbeddingModel, "bge-m3-v1")
    new_model = await session.get(EmbeddingModel, "bge-m3-v2")
    assert old_model is not None and old_model.is_default is True
    assert new_model is not None and new_model.is_default is False

    migration = await session.get(ModelMigration, uuid.UUID(migration_id))
    assert migration.status == MigrationStatus.ROLLED_BACK


@pytest.mark.asyncio
async def test_migration_canary_thresholds(
    session, migration_service, qdrant_client
):
    """Test canary similarity thresholds against the same document set."""
    documents = await _seed_documents(session, count=3)
    migration_id = await migration_service.init_migration(
        new_model_name="bge-m3-v2",
        new_dimension=1024,
    )

    # Good similarity
    qdrant_client.retrieve_points.return_value = _points_for(documents)
    migration_service.embedding_new.embed_texts = AsyncMock(
        side_effect=lambda texts: [[0.7, 0.7, 0.7, 0.7] for _ in texts]
    )
    result = await migration_service.canary_reindex(migration_id, percentage=1.0)
    assert result["passed"] is True

    # Orthogonal vectors -> low similarity
    qdrant_client.retrieve_points.return_value = [
        qdrant_models.PointStruct(
            id=str(doc.id), vector=[1.0, 0.0, 0.0, 0.0], payload={}
        )
        for doc in documents
    ]
    migration_service.embedding_new.embed_texts = AsyncMock(
        side_effect=lambda texts: [[0.0, 1.0, 0.0, 0.0] for _ in texts]
    )
    result = await migration_service.canary_reindex(migration_id, percentage=1.0)
    assert result["passed"] is False

    # Identical vectors -> average similarity > 0.95
    qdrant_client.retrieve_points.return_value = [
        qdrant_models.PointStruct(
            id=str(doc.id), vector=[0.99, 0.99, 0.99, 0.99], payload={}
        )
        for doc in documents
    ]
    migration_service.embedding_new.embed_texts = AsyncMock(
        side_effect=lambda texts: [[0.99, 0.99, 0.99, 0.99] for _ in texts]
    )
    result = await migration_service.canary_reindex(migration_id, percentage=1.0)
    assert result["passed"] is False


@pytest.mark.asyncio
async def test_migration_promotion_guards(session, migration_service):
    """Promotion is blocked until canary, snapshot and backfill are complete."""
    migration_id = await migration_service.init_migration(
        new_model_name="bge-m3-v2",
        new_dimension=1024,
    )

    with pytest.raises(ValueError, match="Cannot promote without passed canary"):
        await migration_service.promote(migration_id)

    migration = await session.get(ModelMigration, uuid.UUID(migration_id))
    migration.canary_passed = True
    await session.commit()

    with pytest.raises(ValueError, match="Cannot promote without snapshot"):
        await migration_service.promote(migration_id)

    migration.snapshot_s3_key = "snapshots/test.snapshot"
    migration.backfill_processed = 50
    migration.backfill_total = 100
    await session.commit()

    with pytest.raises(ValueError, match="Cannot promote before backfill is complete"):
        await migration_service.promote(migration_id)

    migration.backfill_processed = 100
    await session.commit()

    await migration_service.promote(migration_id)

    old_model = await session.get(EmbeddingModel, "bge-m3-v1")
    new_model = await session.get(EmbeddingModel, "bge-m3-v2")
    assert old_model is not None and old_model.is_default is False
    assert new_model is not None and new_model.is_default is True


@pytest.mark.asyncio
async def test_migration_cleanup_guards(session, migration_service):
    """Cleanup respects the stable period and the force flag."""
    migration = ModelMigration(
        id=uuid.uuid4(),
        old_model_name="bge-m3-v1",
        new_model_name="bge-m3-v2",
        old_collection="documents",
        new_collection="documents_v2",
        new_hf_model="BAAI/bge-m3-v2",
        status=MigrationStatus.PROMOTED,
        promoted_at=datetime.now(),
    )
    session.add(migration)
    await session.commit()

    with pytest.raises(ValueError, match="Cleanup not allowed"):
        await migration_service.cleanup_old_collection(str(migration.id))

    await migration_service.cleanup_old_collection(str(migration.id), force=True)
    migration = await session.get(ModelMigration, migration.id)
    assert migration.status == MigrationStatus.CLEANED

    migration = ModelMigration(
        id=uuid.uuid4(),
        old_model_name="bge-m3-v1",
        new_model_name="bge-m3-v2",
        old_collection="documents",
        new_collection="documents_v2",
        new_hf_model="BAAI/bge-m3-v2",
        status=MigrationStatus.PROMOTED,
        promoted_at=datetime.now()
        - timedelta(days=settings.migration.stable_days + 1),
    )
    session.add(migration)
    await session.commit()

    await migration_service.cleanup_old_collection(str(migration.id), force=False)
    migration = await session.get(ModelMigration, migration.id)
    assert migration.status == MigrationStatus.CLEANED


@pytest.mark.asyncio
async def test_full_reindex_from_postgres(
    session, migration_service, qdrant_client
):
    """Full reindex embeds every live document and upserts them."""
    documents = await _seed_documents(session, count=3)
    migration_service.embedding_old.embed_texts = AsyncMock(
        side_effect=lambda texts: [[0.1, 0.2, 0.3, 0.4] for _ in texts]
    )

    result = await migration_service.full_reindex_from_postgres("test_collection")

    assert result["processed"] == len(documents)
    assert result["total"] == len(documents)
    assert result["collection"] == "test_collection"
    qdrant_client.upsert_points.assert_awaited_once()


@pytest.mark.asyncio
async def test_migration_status(session, migration_service):
    """Status reporting exposes persisted migration fields."""
    migration = ModelMigration(
        id=uuid.uuid4(),
        old_model_name="bge-m3-v1",
        new_model_name="bge-m3-v2",
        old_collection="documents",
        new_collection="documents_v2",
        new_hf_model="BAAI/bge-m3-v2",
        status=MigrationStatus.INIT,
        created_at=datetime.now(),
        updated_at=datetime.now(),
    )
    session.add(migration)
    await session.commit()

    status = await migration_service.status(str(migration.id))

    assert status["id"] == str(migration.id)
    assert status["old_model_name"] == "bge-m3-v1"
    assert status["new_model_name"] == "bge-m3-v2"
    assert status["status"] == MigrationStatus.INIT
    assert status["promoted_at"] is None
    assert status["cleaned_at"] is None
