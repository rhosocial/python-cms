# src/rhosocial/cms/schema/_ddl.py
"""Shared DDL construction for the ``cms`` schema.

``rhosocial-activerecord`` gives a model's *declarations*; it does not build
``CREATE TABLE`` for an application. This package is the consumer that turns
those declarations into statements, bound to the active dialect.

DDL stays out of ``models/`` on purpose: models own the Python side, this
package owns the SQL side. Every helper here schema-qualifies its table with
:data:`rhosocial.cms.tables.SCHEMA`, so no statement can be created in the
connection's default schema by accident.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import TYPE_CHECKING, Any, ClassVar, cast

from rhosocial.activerecord.backend.expression import (
    Column,
    ColumnCheckConstraint,
    ColumnConstraint,
    ColumnDefaultConstraint,
    ColumnDefinition,
    ColumnForeignKeyConstraint,
    ColumnNotNullConstraint,
    ColumnPrimaryKeyConstraint,
    ColumnUniqueConstraint,
    CreateIndexStatement,
    CreateTableStatement,
    DropTableStatement,
    Literal,
)
from rhosocial.activerecord.backend.expression.column_types import IntegerColumn
from rhosocial.activerecord.backend.expression.objects import Index, Table
from rhosocial.activerecord.backend.expression.predicates import ComparisonPredicate
from rhosocial.activerecord.backend.expression.statements import ReferentialAction
from rhosocial.activerecord.backend.expression.types import DataType

from ..tables import SCHEMA

if TYPE_CHECKING:
    from rhosocial.activerecord.backend.dialect.base import SQLDialectBase
    from rhosocial.activerecord.backend.expression.bases import SQLPredicate, SQLValue


class TableDdl(ABC):
    """One table's DDL declaration: the table plus its standalone indexes.

    Schema modules subclass this per table and the package-level
    :class:`rhosocial.cms.schema.CmsSchema` orders the subclasses.
    """

    NAME: ClassVar[str]

    @classmethod
    @abstractmethod
    def create_table(cls, ddl: CmsDdl) -> CreateTableStatement:
        """The ``CREATE TABLE IF NOT EXISTS`` statement of this table."""

    @classmethod
    @abstractmethod
    def create_indexes(cls, ddl: CmsDdl) -> tuple[CreateIndexStatement, ...]:
        """The ``CREATE INDEX IF NOT EXISTS`` statements of this table."""


class CmsDdl:
    """Builds ``cms``-qualified DDL nodes against one dialect.

    A thin value object around the dialect: it knows the schema name and the
    statement classes, and nothing about any particular table.
    """

    def __init__(self, dialect: SQLDialectBase) -> None:
        self._dialect = dialect

    @property
    def dialect(self) -> SQLDialectBase:
        """The dialect every expression built here is rendered with."""
        return self._dialect

    def table(self, name: str) -> Table:
        """A reference to ``cms.<name>``."""
        return Table(self._dialect, name, schema_name=SCHEMA)

    def create_table(
        self,
        name: str,
        columns: list[ColumnDefinition],
    ) -> CreateTableStatement:
        """``CREATE TABLE IF NOT EXISTS cms.<name> (...)``."""
        return CreateTableStatement(
            self._dialect,
            table=self.table(name),
            columns=columns,
            if_not_exists=True,
        )

    def drop_table(self, name: str) -> DropTableStatement:
        """``DROP TABLE IF EXISTS cms.<name>``."""
        return DropTableStatement(self._dialect, self.table(name), if_exists=True)

    def index(
        self,
        name: str,
        table: str,
        columns: list[str],
        *,
        unique: bool = False,
        where: SQLPredicate | None = None,
    ) -> CreateIndexStatement:
        """``CREATE INDEX IF NOT EXISTS <name> ON cms.<table> (...)``.

        ``where`` makes it a partial index; ``unique`` a unique one. Indexes
        cannot be inlined in ``CREATE TABLE``, so they are always standalone.
        """
        return CreateIndexStatement(
            self._dialect,
            index=Index(self._dialect, name),
            table=self.table(table),
            columns=list(columns),
            unique=unique,
            if_not_exists=True,
            where=where,
        )

    def at_least(self, column: str, value: int) -> SQLPredicate:
        """``"<column>" >= <value>`` for a CHECK position.

        The literal is built inline because a CHECK clause accepts no bind
        parameters; a parameterised predicate would render ``%s`` and fail when
        the DDL is executed.
        """
        # A Literal is a valid predicate operand at run time; the predicate's
        # annotation names SQLValue only, so the cast restores the runtime fact.
        return ComparisonPredicate(
            self._dialect,
            ">=",
            IntegerColumn(self._dialect, column),
            cast("SQLValue", Literal(self._dialect, value, inline=True)),
        )

    def equals(self, column: str, value: Any) -> SQLPredicate:
        """``"<column>" = <value>`` with an inline literal, for index predicates.

        A partial index's ``WHERE`` accepts no bind parameters for the same
        reason a CHECK does not.
        """
        return ComparisonPredicate(
            self._dialect,
            "=",
            Column(self._dialect, column),
            cast("SQLValue", Literal(self._dialect, value, inline=True)),
        )

    def column(
        self,
        name: str,
        data_type: DataType,
        *,
        primary_key: bool = False,
        not_null: bool = False,
        unique: bool = False,
        default: Any = None,
        references: tuple[str, str] | None = None,
        on_delete: ReferentialAction | None = None,
        check: SQLPredicate | None = None,
    ) -> ColumnDefinition:
        """Build one column definition.

        ``references`` is ``(table, column)`` in the same schema; combined with
        ``on_delete`` it emits a column-level ``FOREIGN KEY``. ``check`` must
        render without bind parameters -- a CHECK position accepts none -- so
        its literals are built inline by the caller.
        """
        constraints: list[ColumnConstraint] = []
        if primary_key:
            constraints.append(
                ColumnConstraint(
                    self._dialect,
                    branch=ColumnPrimaryKeyConstraint(self._dialect),
                )
            )
        if not_null:
            constraints.append(
                ColumnConstraint(
                    self._dialect,
                    branch=ColumnNotNullConstraint(self._dialect),
                )
            )
        if unique:
            constraints.append(
                ColumnConstraint(
                    self._dialect,
                    branch=ColumnUniqueConstraint(self._dialect),
                )
            )
        if default is not None:
            constraints.append(
                ColumnConstraint(
                    self._dialect,
                    branch=ColumnDefaultConstraint(self._dialect, default),
                )
            )
        if references is not None:
            target_table, target_column = references
            constraints.append(
                ColumnConstraint(
                    self._dialect,
                    branch=ColumnForeignKeyConstraint(
                        self._dialect,
                        (self.table(target_table), [target_column]),
                        on_delete=on_delete,
                    ),
                )
            )
        if check is not None:
            constraints.append(
                ColumnConstraint(
                    self._dialect,
                    branch=ColumnCheckConstraint(self._dialect, check),
                )
            )
        return ColumnDefinition(
            self._dialect,
            name,
            data_type,
            constraints=constraints or None,
        )
