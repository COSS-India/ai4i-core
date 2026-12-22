"""Sessions on the harness database for code that runs outside a request
(tool gateway, run worker, background tasks)."""

from ai4i_core.bootstrap.database import get_engine
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker


def session_factory() -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(get_engine(), class_=AsyncSession, expire_on_commit=False)
