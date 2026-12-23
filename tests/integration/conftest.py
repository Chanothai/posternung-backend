"""fixture ของเทส integration ที่ commit จริงและต้องเก็บกวาดเอง (INF-61)"""

from __future__ import annotations

import pytest_asyncio
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from tests.conftest import TEST_DATABASE_URL
from tests.release_job_support import World, cleanup, seed_world


@pytest_asyncio.fixture
async def inf61_engine():
    engine = create_async_engine(TEST_DATABASE_URL)
    await cleanup(engine)
    try:
        yield engine
    finally:
        await cleanup(engine)
        await engine.dispose()


@pytest_asyncio.fixture
async def inf61_world(inf61_engine) -> World:
    return await seed_world(inf61_engine)


@pytest_asyncio.fixture
async def inf61_session_factory(inf61_engine):
    return async_sessionmaker(inf61_engine, expire_on_commit=False)
