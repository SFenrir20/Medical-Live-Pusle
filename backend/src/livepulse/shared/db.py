import logging
from time import perf_counter

from sqlalchemy import event
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase

from .config import settings

# Per process: the API runs 3 processes and the worker 1, so (5 + 10) x 4 = 60 connections at most,
# well under PostgreSQL's 100.
engine = create_async_engine(settings.database_url, pool_pre_ping=True, pool_size=5, max_overflow=10)
SessionLocal = async_sessionmaker(engine, expire_on_commit=False)

SLOW_SQL_S = 0.5
sql_log = logging.getLogger('livepulse.sql')


def shape(statement: str) -> str:
    """The query's form only: values travel as separate parameters and are never logged."""
    return ' '.join(statement.split())[:300]


def watch_slow_queries(target) -> None:
    """Log every query slower than SLOW_SQL_S, so what still drags shows up in the server log."""
    @event.listens_for(target, 'before_cursor_execute')
    def started(conn, cursor, statement, parameters, context, executemany):
        if context is not None:
            context._lp_started = perf_counter()

    @event.listens_for(target, 'after_cursor_execute')
    def finished(conn, cursor, statement, parameters, context, executemany):
        began = getattr(context, '_lp_started', None)
        if began is not None and (took := perf_counter() - began) >= SLOW_SQL_S:
            sql_log.warning('Slow SQL %.0f ms: %s', took * 1000, shape(statement))


watch_slow_queries(engine.sync_engine)


class Base(DeclarativeBase):
    pass


async def get_session():
    async with SessionLocal() as session:
        yield session
