# src/rhosocial/cms/repositories/accessibility.py
"""Persistence port of the accessibility acknowledgements.

The rows are append-only decisions about a version, never part of it. Lookups
are by document first and by version second because the framework's predicate
builder does not yet constrain a UUID *primary-key* column in a where clause
(same-column filters on ordinary UUID columns do resolve), so a version filter
runs over the acknowledged rows of its document -- a bounded set, since each
acknowledgement names one code of one version.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from typing import cast
from uuid import UUID

from ..domain import Acknowledgement, FindingCode
from ..models import AccessibilityAckModel
from ..storage import ConnectionSource

__all__ = [
    "AccessibilityAckRepository",
    "ActiveRecordAccessibilityAckRepository",
    "InMemoryAccessibilityAckRepository",
]


class AccessibilityAckRepository(ABC):
    """Storage of the decisions to publish despite a warning."""

    @abstractmethod
    async def record(
        self,
        acknowledgements: Sequence[Acknowledgement],
    ) -> tuple[Acknowledgement, ...]:
        """Append the new decisions and return every row of their versions."""

    @abstractmethod
    async def recorded(
        self,
        document_id: UUID,
        version_id: UUID,
    ) -> tuple[Acknowledgement, ...]:
        """The acknowledgements already recorded for one version."""


class ActiveRecordAccessibilityAckRepository(AccessibilityAckRepository):
    """Reads and writes ``cms.accessibility_acks`` through its row model."""

    def __init__(self, connections: ConnectionSource | None = None) -> None:
        self._connections = connections

    @asynccontextmanager
    async def _scope(self, *, write: bool = False) -> AsyncIterator[None]:
        """Borrow a connection for one section, in a transaction when writing."""
        if self._connections is None:
            yield
            return
        async with self._connections.connection() as backend:
            if write:
                async with backend.transaction():
                    yield
            else:
                yield

    @staticmethod
    def _order(rows: Sequence[AccessibilityAckModel]) -> tuple[AccessibilityAckModel, ...]:
        """Deterministic order: version, code, actor."""
        return tuple(sorted(rows, key=lambda row: (str(row.version_id), row.code, row.actor)))

    @staticmethod
    def _to_domain(row: AccessibilityAckModel) -> Acknowledgement:
        return Acknowledgement(
            document_id=row.document_id,
            version_id=row.version_id,
            code=FindingCode(row.code),
            actor=row.actor,
            reason=row.reason,
            created_at=row.created_at,
        )

    @staticmethod
    def _to_row(acknowledgement: Acknowledgement) -> AccessibilityAckModel:
        return AccessibilityAckModel.model_validate(
            {
                "document_id": acknowledgement.document_id,
                "version_id": acknowledgement.version_id,
                "code": acknowledgement.code.value,
                "actor": acknowledgement.actor,
                "reason": acknowledgement.reason,
                "created_at": acknowledgement.created_at,
            }
        )

    async def _rows_of_document(self, document_id: UUID) -> list[AccessibilityAckModel]:
        """Every acknowledgement row of one document.

        ``document_id`` is an ordinary (non-key) UUID column, which the
        framework's filter resolves; ``version_id`` is part of the primary key
        and is compared per row by the caller instead.
        """
        return cast(
            list[AccessibilityAckModel],
            await AccessibilityAckModel.find_all(
                AccessibilityAckModel.c.document_id == document_id
            ),
        )

    async def record(
        self,
        acknowledgements: Sequence[Acknowledgement],
    ) -> tuple[Acknowledgement, ...]:
        """Insert the missing decisions, leaving an existing key untouched."""
        if not acknowledgements:
            return ()
        document_id = acknowledgements[0].document_id
        async with self._scope(write=True):
            rows = await self._rows_of_document(document_id)
            present = {(str(row.version_id), row.code, row.actor) for row in rows}
            for acknowledgement in acknowledgements:
                key = (
                    str(acknowledgement.version_id),
                    acknowledgement.code.value,
                    acknowledgement.actor,
                )
                if key in present:
                    continue
                row = self._to_row(acknowledgement)
                await row.save()
                rows.append(row)
                present.add(key)
        return tuple(self._to_domain(row) for row in self._order(rows))

    async def recorded(
        self,
        document_id: UUID,
        version_id: UUID,
    ) -> tuple[Acknowledgement, ...]:
        """The rows already recorded for that exact version."""
        async with self._scope():
            rows = await self._rows_of_document(document_id)
        wanted = str(version_id)
        return tuple(
            self._to_domain(row) for row in self._order(rows) if str(row.version_id) == wanted
        )


class InMemoryAccessibilityAckRepository(AccessibilityAckRepository):
    """The same port in memory, for tests and the SQLite surfaces."""

    def __init__(self) -> None:
        self._rows: dict[tuple[str, str, str], Acknowledgement] = {}

    @staticmethod
    def _key(acknowledgement: Acknowledgement) -> tuple[str, str, str]:
        return (
            str(acknowledgement.version_id),
            acknowledgement.code.value,
            acknowledgement.actor,
        )

    def _order(self, rows: Sequence[Acknowledgement]) -> tuple[Acknowledgement, ...]:
        return tuple(sorted(rows, key=lambda row: (str(row.version_id), row.code.value, row.actor)))

    async def record(
        self,
        acknowledgements: Sequence[Acknowledgement],
    ) -> tuple[Acknowledgement, ...]:
        for acknowledgement in acknowledgements:
            self._rows.setdefault(self._key(acknowledgement), acknowledgement)
        return self._order(tuple(self._rows.values()))

    async def recorded(
        self,
        document_id: UUID,
        version_id: UUID,
    ) -> tuple[Acknowledgement, ...]:
        wanted = str(version_id)
        return self._order(
            tuple(
                acknowledgement
                for acknowledgement in self._rows.values()
                if str(acknowledgement.version_id) == wanted
                and acknowledgement.document_id == document_id
            )
        )
