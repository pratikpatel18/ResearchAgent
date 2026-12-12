import pytest
import pytest_asyncio
from sqlalchemy.pool import NullPool

from config import get_settings
from db.session import make_sessionmaker


@pytest.fixture(autouse=True)
def _clear_settings_cache():
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


@pytest_asyncio.fixture
async def session():
    from sqlalchemy.ext.asyncio import create_async_engine

    engine = create_async_engine(get_settings().database_url, poolclass=NullPool)
    async with make_sessionmaker(engine)() as s:
        yield s
    await engine.dispose()
