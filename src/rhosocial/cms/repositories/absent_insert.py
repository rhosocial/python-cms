# src/rhosocial/cms/repositories/absent_insert.py
"""Insert-if-absent stated as a transaction, never as a statement clause.

A duplicate natural key is a fact about the stored data, so the CMS reads it as
one: the key is probed first, a row already holding it is the answer, and only
an absent key is written. The window between the probe and the write is covered
by the transaction the caller already holds -- when a concurrent writer wins
that window, the failed insert is undone at a savepoint inside the caller's
transaction and the winner is read back. No statement in this package asks the
server to skip a duplicate row; the transaction is what keeps the key unique.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any, Protocol, runtime_checkable

from rhosocial.activerecord.backend.errors import IntegrityError


@runtime_checkable
class KeyProbe(Protocol):
    """Answers whether a row already holds one natural key."""

    async def presents(self) -> bool: ...


class ModelProbe:
    """A natural key read through a row model's own query API.

    ``fields`` are equality filters on model names, so the probe is answered by
    the same layer that writes the row: a column rename cannot make the two
    disagree.
    """

    def __init__(self, model: Any, **fields: Any) -> None:
        self._model = model
        self._fields = fields

    async def presents(self) -> bool:
        """Whether any row matches every field of the key."""
        rows = await self._model.find_all(self._fields)
        return bool(rows)


class AbsentInsert:
    """Writes one row whose natural key may already be taken.

    The caller supplies the insert it would have run anyway; this object adds
    the probe and the recovery. :meth:`run` returns ``True`` when this call
    wrote the row and ``False`` when a row already held the key -- both cases
    leave the caller's transaction usable.
    """

    def __init__(self, backend: Any, probe: KeyProbe) -> None:
        self._backend = backend
        self._probe = probe

    async def run(self, sql: str, params: Sequence[Any]) -> bool:
        """Insert unless the key is taken; a lost race is the existing row."""
        if await self._probe.presents():
            return False
        manager = self._backend.transaction_manager
        savepoint: str | None = None
        if self._backend.in_transaction and await manager.supports_savepoint():
            savepoint = await manager.savepoint()
        try:
            await self._backend.execute(sql, params)
        except IntegrityError:
            if savepoint is not None:
                await manager.rollback_to(savepoint)
                await manager.release(savepoint)
            elif self._backend.in_transaction:
                # No recovery point in an open transaction: the caller's unit of
                # work is already lost, so the failure belongs to the caller and
                # must not be read as "someone else won the key".
                raise
            if await self._probe.presents():
                return False
            raise
        if savepoint is not None:
            await manager.release(savepoint)
        return True
