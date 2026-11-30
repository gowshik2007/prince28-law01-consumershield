from datetime import date
from uuid import uuid4

import pytest
from sqlalchemy import func, select

from consumershield.db.chunks import ChunkRepository
from consumershield.db.models import Chunk, Document, Page
from consumershield.db.session import make_engine, make_sessionmaker
from consumershield.ingest.chunk import chunk_pages


@pytest.fixture
async def chunk_world():
    """A real PostgreSQL database for chunk repository integration tests."""
    import os

    from consumershield.config import Settings

    database_url = os.environ.get("TEST_DATABASE_URL")
    if not database_url:
        pytest.skip("set TEST_DATABASE_URL to run integration tests")

    settings = Settings(
        app_env="ci",
        database_url=database_url,
        _env_file=None,
    )
    engine = make_engine(settings)
    sessionmaker = make_sessionmaker(engine)

    document_id = None

    try:
        async with sessionmaker() as session:
            document = Document(
                external_id=f"chunk-test-{uuid4().hex}",
                title="Chunk repository integration test",
                source_url="https://example.com/test.pdf",
                licence="Test licence",
                doc_type="circular",
                published_on=date(2025, 1, 1),
                sha256=uuid4().hex + uuid4().hex,
                metadata_={
                    "kind": "circular",
                    "year": 2025,
                    "extract": {"status": "old"},
                    "parser": {"name": "test"},
                    "pages": 1,
                },
            )
            session.add(document)
            await session.flush()

            document_id = document.id

            session.add(
                Page(
                    document_id=document.id,
                    page_no=1,
                    text=("Section 1. Definitions. " + "This is a test legal provision. " * 100),
                    headings=["Section 1"],
                )
            )
            await session.commit()

        yield {
            "sessionmaker": sessionmaker,
            "document_id": document_id,
        }

    finally:
        if document_id is not None:
            async with sessionmaker() as session:
                await session.execute(
                    Chunk.__table__.delete().where(Chunk.document_id == document_id)
                )
                await session.execute(
                    Page.__table__.delete().where(Page.document_id == document_id)
                )
                await session.execute(Document.__table__.delete().where(Document.id == document_id))
                await session.commit()

        await engine.dispose()


@pytest.mark.asyncio
async def test_replace_saves_chunks_and_exists_returns_true(chunk_world):
    async with chunk_world["sessionmaker"]() as session:
        document = await session.get(Document, chunk_world["document_id"])
        repo = ChunkRepository(session)

        pieces = chunk_pages(
            await repo.pages(document.id),
            "structure",
            100,
            10,
        )

        count = await repo.replace(document, "structure", pieces)

        assert count > 0
        assert await repo.exists(document.id, "structure") is True
        assert await repo.exists(document.id, "fixed") is False

        stored = await session.scalar(
            select(func.count(Chunk.id)).where(
                Chunk.document_id == document.id,
                Chunk.strategy == "structure",
                Chunk.kind != "parent",
            )
        )
        assert stored == count


@pytest.mark.asyncio
async def test_replace_replaces_existing_chunks_without_duplicates(chunk_world):
    async with chunk_world["sessionmaker"]() as session:
        document = await session.get(Document, chunk_world["document_id"])
        repo = ChunkRepository(session)

        pages = await repo.pages(document.id)
        pieces = chunk_pages(pages, "fixed", 100, 10)

        first_count = await repo.replace(document, "fixed", pieces)
        second_count = await repo.replace(document, "fixed", pieces)

        assert first_count == second_count

        stored = await session.scalar(
            select(func.count(Chunk.id)).where(
                Chunk.document_id == document.id,
                Chunk.strategy == "fixed",
            )
        )
        assert stored == len(pieces)


@pytest.mark.asyncio
async def test_replace_preserves_parent_child_relationships(chunk_world):
    async with chunk_world["sessionmaker"]() as session:
        document = await session.get(Document, chunk_world["document_id"])
        repo = ChunkRepository(session)

        pieces = chunk_pages(
            await repo.pages(document.id),
            "structure",
            100,
            10,
        )

        await repo.replace(document, "structure", pieces)

        parents = list(
            await session.scalars(
                select(Chunk).where(
                    Chunk.document_id == document.id,
                    Chunk.kind == "parent",
                )
            )
        )

        children = list(
            await session.scalars(
                select(Chunk).where(
                    Chunk.document_id == document.id,
                    Chunk.parent_id.is_not(None),
                )
            )
        )

        if parents:
            assert children
            parent_ids = {parent.id for parent in parents}
            assert all(child.parent_id in parent_ids for child in children)


@pytest.mark.asyncio
async def test_refresh_metadata_updates_all_document_chunks(chunk_world):
    async with chunk_world["sessionmaker"]() as session:
        document = await session.get(Document, chunk_world["document_id"])
        repo = ChunkRepository(session)

        pieces = chunk_pages(
            await repo.pages(document.id),
            "structure",
            100,
            10,
        )
        await repo.replace(document, "structure", pieces)

        document.metadata_ = {
            "kind": "circular",
            "year": 2026,
            "record_id": "REC-001",
            "extract": {"status": "success"},
            "parser": {"name": "test"},
            "pages": 1,
        }
        await session.commit()

        await repo.refresh_metadata(document)

        chunks = list(await session.scalars(select(Chunk).where(Chunk.document_id == document.id)))

        assert chunks
        for chunk in chunks:
            assert chunk.metadata_["kind"] == "circular"
            assert chunk.metadata_["year"] == 2026
            assert chunk.metadata_["record_id"] == "REC-001"
            assert chunk.metadata_["doc_type"] == "circular"
            assert "extract" not in chunk.metadata_
            assert "parser" not in chunk.metadata_
            assert "pages" not in chunk.metadata_
