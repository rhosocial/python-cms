# src/rhosocial/cms/storage.py
"""Database backends owned by the composition root.

The container owns the connection pool and its lifetime; repositories and
actions only borrow a connection for the duration of one SQL section. The
production backend is PostgreSQL through ``rhosocial-activerecord``; tests
substitute a SQLite backend with the same two-method seam
(:meth:`Storage.connection` and :meth:`Storage.ping`).

Async only: the PostgreSQL driver (psycopg) and the MCP/FastAPI shells are
async, so a synchronous twin would be a second implementation with nothing to
run it. The CLI surface, when it arrives, brings its own sync storage.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any, Protocol, runtime_checkable

from rhosocial.activerecord.backend.impl.postgres.backend.async_backend import (
    AsyncPostgresBackend,
)
from rhosocial.activerecord.backend.impl.postgres.config import PostgresConnectionConfig
from rhosocial.activerecord.backend.expression import QueryStatement
from rhosocial.activerecord.backend.expression.value_types.parameter import Parameter
from rhosocial.activerecord.connection.pool.async_pool import AsyncBackendPool
from rhosocial.activerecord.connection.pool.config import PoolConfig

from .settings import Settings

__all__ = ["ConnectionSource", "PostgresStorage", "Storage"]


@runtime_checkable
class ConnectionSource(Protocol):
    """Something a repository can borrow one backend connection from."""

    def connection(self, timeout: float | None = None) -> Any: ...


@runtime_checkable
class Storage(ConnectionSource, Protocol):
    """A connection source that can also be opened, closed and pinged."""

    async def open(self) -> None: ...

    async def close(self) -> None: ...

    async def ping(self, timeout_seconds: float = 2.0) -> bool: ...

    def connection(self, timeout: float | None = None) -> Any: ...


class PostgresStorage:
    """The PostgreSQL backend pool of one CMS process.

    One pool serves every CMS row model: a request borrows a connection from
    it for its SQL section, and the ActiveRecord class-level backend is only a
    fallback for code that runs outside a pool context (DDL, tests).
    """

    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self._pool: AsyncBackendPool | None = None

    def __repr__(self) -> str:
        return f"PostgresStorage(database={self._settings.database.name!r})"

    @property
    def pool(self) -> AsyncBackendPool:
        """The opened pool; use :meth:`open` first."""
        if self._pool is None:
            raise RuntimeError("PostgresStorage is not open")
        return self._pool

    def connection_config(self) -> PostgresConnectionConfig:
        """The typed PostgreSQL coordinates of this deployment.

        The schema is a connection concern, applied as ``default_schema``:
        object references are qualified with it unless a model declares its
        own, and the session's ``search_path`` is never changed. It comes from
        ``CMS_DB_SCHEMA``; nothing in the model or DDL layer names it.
        """
        database = self._settings.database
        return PostgresConnectionConfig(
            host=database.host,
            port=database.port,
            database=database.name,
            username=database.user,
            password=database.password,
            default_schema=database.schema,
        )

    def pool_config(self) -> PoolConfig:
        """The pool parameters, with one backend per pooled connection."""
        config = self.connection_config()

        def factory() -> AsyncPostgresBackend:
            return AsyncPostgresBackend(connection_config=config)

        return PoolConfig(
            min_size=self._settings.pool_min_size,
            max_size=self._settings.pool_max_size,
            timeout=self._settings.pool_timeout,
            backend_factory=factory,
        )

    async def open(self) -> None:
        """Create the pool and warm its minimum connections."""
        if self._pool is None:
            self._pool = await AsyncBackendPool.create(self.pool_config())

    async def close(self) -> None:
        """Release every pooled connection."""
        if self._pool is not None:
            await self._pool.close()
            self._pool = None

    @asynccontextmanager
    async def connection(self, timeout: float | None = None) -> AsyncIterator[Any]:
        """Borrow one connection for one SQL section."""
        async with self.pool.connection(timeout) as backend:
            yield backend

    async def ping(self, timeout_seconds: float = 2.0) -> bool:
        """One bounded round trip, for the readiness probe."""
        if self._pool is None:
            return False
        try:
            async with self.connection(timeout=timeout_seconds) as backend:
                probe = QueryStatement(
                    backend.dialect, select=[Parameter(backend.dialect, 1)]
                )
                sql, params = probe.to_sql()
                await backend.execute(sql, params)
                return True
        except Exception:  # noqa: BLE001 - a probe reports, it never raises
            return False
