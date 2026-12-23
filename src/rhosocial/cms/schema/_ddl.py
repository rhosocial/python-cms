# src/rhosocial/cms/schema/_ddl.py
"""Shared DDL construction for the CMS tables.

``rhosocial-activerecord`` gives a model's *declarations*; it does not build
``CREATE TABLE`` for an application. This package is the consumer that turns
those declarations into statements, bound to the active dialect.

DDL stays out of ``models/`` on purpose: models own the Python side, this
package owns the SQL side. Every helper here renders an *unqualified* table
name: the deployment's schema is a connection concern (``search_path``), and
:class:`rhosocial.cms.schema.CmsSchema` is the one place that receives it as an
argument and creates it when absent.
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
    TableConstraint,
    TableForeignKeyConstraint,
    TablePrimaryKeyConstraint,
    TableUniqueConstraint,
)

#: The inline value expression was called ``Literal`` and is ``Parameter`` after
#: the parameter refactor; both take ``(dialect, value, inline=...)``. Importing
#: either keeps the CMS working against a released core and against the refactor.
try:  # pragma: no cover - the branch is the core version, not CMS logic
    from rhosocial.activerecord.backend.expression import Parameter as Literal
except ImportError:  # pragma: no cover
    from rhosocial.activerecord.backend.expression import Literal
from rhosocial.activerecord.backend.expression.column_types import IntegerColumn
from rhosocial.activerecord.backend.expression.objects import Index, Table
from rhosocial.activerecord.backend.expression.predicates import ComparisonPredicate
from rhosocial.activerecord.backend.expression.statements import ReferentialAction
from rhosocial.activerecord.backend.expression.types import DataType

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

    @classmethod
    def extra_statements(
        cls,
        ddl: CmsDdl,
        schema: str | None = None,
    ) -> tuple[tuple[str, tuple[Any, ...]], ...]:
        """Statements the expression layer cannot express, if this table owns any.

        A table normally owns none. The exception is PostgreSQL text search:
        functions and triggers are not nodes of the expression layer, so a
        table that needs them emits the raw, idempotent SQL here. ``schema`` is
        the deployment namespace, for the raw SQL that has to name objects
        itself (a function's body cannot rely on a session ``search_path`` the
        backend no longer sets). The default keeps every other table free of
        raw SQL.
        """
        return ()


class CmsDdl:
    """Builds unqualified DDL nodes against one dialect.

    A thin value object around the dialect: it knows the statement classes and
    nothing about any particular table or deployment. Object references stay
    unqualified here: the backend qualifies them with the effective schema
    (the model's declaration, else the connection's ``default_schema``), and
    raw SQL that must name objects itself receives the schema explicitly.
    """

    def __init__(self, dialect: SQLDialectBase) -> None:
        self._dialect = dialect

    @property
    def dialect(self) -> SQLDialectBase:
        """The dialect every expression built here is rendered with."""
        return self._dialect

    def table(self, name: str) -> Table:
        """A reference to ``<name>``, qualified by the backend when it renders."""
        return Table(self._dialect, name)

    def create_table(
        self,
        name: str,
        columns: list[ColumnDefinition],
        *,
        table_constraints: list[TableConstraint] | None = None,
    ) -> CreateTableStatement:
        """``CREATE TABLE IF NOT EXISTS <name> (...)``.

        ``table_constraints`` carries the constraints that span columns (a
        composite primary key, a deferrable unique pair); column-level ones
        stay embedded in their column definition.
        """
        return CreateTableStatement(
            self._dialect,
            table=self.table(name),
            columns=columns,
            table_constraints=table_constraints,
            if_not_exists=True,
        )

    def primary_key(self, *columns: str, name: str | None = None) -> TableConstraint:
        """A table-level ``PRIMARY KEY (<columns>)``."""
        return TableConstraint(
            self._dialect,
            branch=TablePrimaryKeyConstraint(self._dialect, list(columns)),
            name=name,
        )

    def unique(
        self,
        *columns: str,
        name: str | None = None,
        deferrable: bool = False,
        initially_deferred: bool = False,
    ) -> TableConstraint:
        """A table-level ``UNIQUE (<columns>)``, optionally deferrable.

        A deferrable unique constraint is checked at COMMIT, which lets one
        transaction rewrite a whole ordered list (delete and re-insert, or
        swap positions) without hitting a transient duplicate.
        """
        return TableConstraint(
            self._dialect,
            branch=TableUniqueConstraint(self._dialect, list(columns)),
            name=name,
            deferrable=deferrable,
            initially_deferred=initially_deferred,
        )

    def foreign_key(
        self,
        columns: list[str],
        table: str,
        references: list[str],
        *,
        name: str | None = None,
        on_delete: ReferentialAction | None = None,
    ) -> TableConstraint:
        """A table-level ``FOREIGN KEY (<columns>) REFERENCES <table> (<references>)``.

        The table-level form is what a composite reference needs: a column-level
        constraint names a single column, while a mapping row's parent is
        identified by ``(version_id, parent_block_id)`` together.
        """
        return TableConstraint(
            self._dialect,
            branch=TableForeignKeyConstraint(
                self._dialect,
                list(columns),
                (self.table(table), list(references)),
                on_delete=on_delete,
            ),
            name=name,
        )

    def drop_table(self, name: str) -> DropTableStatement:
        """``DROP TABLE IF EXISTS <name>``."""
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
        """``CREATE INDEX IF NOT EXISTS <name> ON <table> (...)``.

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
