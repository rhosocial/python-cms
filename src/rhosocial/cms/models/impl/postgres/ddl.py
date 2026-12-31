# src/rhosocial/cms/models/impl/postgres/ddl.py
"""Declaration base for the CMS tables, expressed in PostgreSQL DDL.

A table's *declaration* lives here: which columns, constraints and indexes it
has. It does not decide how the statements are applied -- the deployment does,
through the backend CLI, over the named queries in
:mod:`rhosocial.cms.models.impl.postgres.queries`. The CMS is PostgreSQL-only,
so every statement is built on the PostgreSQL dialect and PostgreSQL-only
features use that backend's typed nodes.

The declarations sit beside the row models, in the one vendor directory
(``models/impl/postgres``), because a declaration is cast in its vendor's typed
statements and therefore belongs to that vendor, not to the models package's
portable surface. Every helper here renders an *unqualified* table name: the
deployment's schema is a connection concern (``search_path``), and
:class:`rhosocial.cms.models.impl.postgres.schema.CmsSchema` is the one place
that receives it as an argument.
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
    Parameter,
    TableConstraint,
    TableForeignKeyConstraint,
    TablePrimaryKeyConstraint,
    TableUniqueConstraint,
)
from rhosocial.activerecord.backend.expression.column_types import IntegerColumn
from rhosocial.activerecord.backend.expression.objects import Index, Table
from rhosocial.activerecord.backend.expression.predicates import ComparisonPredicate
from rhosocial.activerecord.backend.expression.statements import ReferentialAction
from rhosocial.activerecord.backend.expression.types import DataType
from rhosocial.activerecord.backend.impl.postgres.dialect import PostgresDialect

if TYPE_CHECKING:
    from rhosocial.activerecord.backend.expression.bases import SQLPredicate, SQLValue


class TableDdl(ABC):
    """One table's DDL declaration: the table plus its standalone indexes.

    Schema modules subclass this per table and the package-level plan
    (:mod:`rhosocial.cms.models.impl.postgres.migration`) orders the named queries these
    declarations provide. Every builder takes the PostgreSQL dialect and
    returns a typed statement; none of them renders or executes anything.
    """

    NAME: ClassVar[str]

    @classmethod
    @abstractmethod
    def create_table(cls, dialect: PostgresDialect) -> CreateTableStatement:
        """The ``CREATE TABLE IF NOT EXISTS`` statement of this table."""

    @classmethod
    def create_indexes(
        cls,
        dialect: PostgresDialect,
    ) -> tuple[CreateIndexStatement, ...]:
        """The ``CREATE INDEX IF NOT EXISTS`` statements of this table."""
        return ()

    # -- statement building -------------------------------------------------
    @classmethod
    def table(cls, dialect: PostgresDialect, name: str) -> Table:
        """A reference to ``<name>``, qualified by the backend when it renders."""
        return Table(dialect, name)

    @classmethod
    def table_statement(
        cls,
        dialect: PostgresDialect,
        columns: list[ColumnDefinition],
        *,
        table_constraints: list[TableConstraint] | None = None,
    ) -> CreateTableStatement:
        """``CREATE TABLE IF NOT EXISTS <NAME> (...)``.

        ``table_constraints`` carries the constraints that span columns (a
        composite primary key, a deferrable unique pair); column-level ones
        stay embedded in their column definition.
        """
        return CreateTableStatement(
            dialect,
            table=cls.table(dialect, cls.NAME),
            columns=columns,
            table_constraints=table_constraints,
            if_not_exists=True,
        )

    @classmethod
    def primary_key(
        cls,
        dialect: PostgresDialect,
        *columns: str,
        name: str | None = None,
    ) -> TableConstraint:
        """A table-level ``PRIMARY KEY (<columns>)``."""
        return TableConstraint(
            dialect,
            branch=TablePrimaryKeyConstraint(dialect, list(columns)),
            name=name,
        )

    @classmethod
    def unique(
        cls,
        dialect: PostgresDialect,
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
            dialect,
            branch=TableUniqueConstraint(dialect, list(columns)),
            name=name,
            deferrable=deferrable,
            initially_deferred=initially_deferred,
        )

    @classmethod
    def foreign_key(
        cls,
        dialect: PostgresDialect,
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
            dialect,
            branch=TableForeignKeyConstraint(
                dialect,
                list(columns),
                (cls.table(dialect, table), list(references)),
                on_delete=on_delete,
            ),
            name=name,
        )

    @classmethod
    def index(
        cls,
        dialect: PostgresDialect,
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
            dialect,
            index=Index(dialect, name),
            table=cls.table(dialect, table),
            columns=list(columns),
            unique=unique,
            if_not_exists=True,
            where=where,
        )

    @classmethod
    def at_least(
        cls,
        dialect: PostgresDialect,
        column: str,
        value: int,
    ) -> SQLPredicate:
        """``"<column>" >= <value>`` for a CHECK position.

        The value is built inline because a CHECK clause accepts no bind
        parameters; a parameterised predicate would render ``%s`` and fail when
        the DDL is executed.
        """
        # A Parameter is a valid predicate operand at run time; the predicate's
        # annotation names SQLValue only, so the cast restores the runtime fact.
        return ComparisonPredicate(
            dialect,
            ">=",
            IntegerColumn(dialect, column),
            cast("SQLValue", Parameter(dialect, value, inline=True)),
        )

    @classmethod
    def equals(
        cls,
        dialect: PostgresDialect,
        column: str,
        value: Any,
    ) -> SQLPredicate:
        """``"<column>" = <value>`` with an inline value, for index predicates.

        A partial index's ``WHERE`` accepts no bind parameters for the same
        reason a CHECK does not.
        """
        return ComparisonPredicate(
            dialect,
            "=",
            Column(dialect, column),
            cast("SQLValue", Parameter(dialect, value, inline=True)),
        )

    @classmethod
    def column(
        cls,
        dialect: PostgresDialect,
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
        its values are built inline by the caller.
        """
        constraints: list[ColumnConstraint] = []
        if primary_key:
            constraints.append(
                ColumnConstraint(
                    dialect,
                    branch=ColumnPrimaryKeyConstraint(dialect),
                )
            )
        if not_null:
            constraints.append(
                ColumnConstraint(
                    dialect,
                    branch=ColumnNotNullConstraint(dialect),
                )
            )
        if unique:
            constraints.append(
                ColumnConstraint(
                    dialect,
                    branch=ColumnUniqueConstraint(dialect),
                )
            )
        if default is not None:
            constraints.append(
                ColumnConstraint(
                    dialect,
                    branch=ColumnDefaultConstraint(dialect, default),
                )
            )
        if references is not None:
            target_table, target_column = references
            constraints.append(
                ColumnConstraint(
                    dialect,
                    branch=ColumnForeignKeyConstraint(
                        dialect,
                        (cls.table(dialect, target_table), [target_column]),
                        on_delete=on_delete,
                    ),
                )
            )
        if check is not None:
            constraints.append(
                ColumnConstraint(
                    dialect,
                    branch=ColumnCheckConstraint(dialect, check),
                )
            )
        return ColumnDefinition(
            dialect,
            name,
            data_type,
            constraints=constraints or None,
        )
