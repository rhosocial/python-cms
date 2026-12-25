# src/rhosocial/cms/schema/queries/identity.py
"""Named queries for the standalone identity tables, delegated to the library.

The tables ``users``, ``password_auths`` and ``local_tokens`` belong to
``rhosocial.user``: their declarations live in its models and its own named
queries render them. This module adds no second definition -- each function
calls the library's named query for the same table -- it only gives the tables
the dotted path the CMS provisioning plan needs, because the plan's entries
carry no parameters while the library's ``create_table`` takes the table name.

The statements are unqualified, exactly like the CMS content statements: the
deployment's schema is a connection concern (the connection's default schema /
``search_path``, from ``CMS_DB_SCHEMA``), so the identity tables land in the
same schema as the CMS tables. The library's named query has no ``schema``
parameter of its own -- qualification comes from a configured model backend,
which the provisioning process does not have -- so the plan cannot name the
schema per statement. Applying the plan with the schema-qualified connection
the content plan already uses is what places them there; a connection left at
``public`` would place them in ``public``.

The capability modules are imported here, not at the package level, because
importing them is what registers their tables (:data:`rhosocial.user._sources`).
"""

from __future__ import annotations

import rhosocial.user.identity.password  # noqa: F401  (registers password_auths)
import rhosocial.user.identity.token  # noqa: F401  (registers local_tokens)
from rhosocial.activerecord.backend.expression import (
    CreateIndexStatement,
    CreateTableStatement,
    DropTableStatement,
)
from rhosocial.activerecord.backend.impl.postgres.dialect import PostgresDialect
from rhosocial.user.ddl.queries import create_index as user_create_index
from rhosocial.user.ddl.queries import create_table as user_create_table
from rhosocial.user.ddl.queries import drop_table as user_drop_table

from ...tables import IX_LOCAL_TOKENS_USER


def users_table(dialect: PostgresDialect) -> CreateTableStatement:
    """The identity library's ``users`` table."""
    return user_create_table(dialect, table="users", if_not_exists=True)


def password_auths_table(dialect: PostgresDialect) -> CreateTableStatement:
    """The identity library's ``password_auths`` table (cascades from ``users``)."""
    return user_create_table(dialect, table="password_auths", if_not_exists=True)


def local_tokens_table(dialect: PostgresDialect) -> CreateTableStatement:
    """The identity library's ``local_tokens`` table (cascades from ``users``)."""
    return user_create_table(dialect, table="local_tokens", if_not_exists=True)


def ix_local_tokens_user(dialect: PostgresDialect) -> CreateIndexStatement:
    """The identity library's ``idx_local_tokens_user`` index.

    The library declares the index without ``IF NOT EXISTS`` (its own migration
    runs once). The CMS plan is re-applied over a live schema, so the statement
    is marked idempotent here rather than rebuilt: the columns, the table and
    the name stay the library's.
    """
    statement = user_create_index(dialect, table="local_tokens", index=IX_LOCAL_TOKENS_USER)
    statement.if_not_exists = True
    return statement


def local_tokens_drop(dialect: PostgresDialect) -> DropTableStatement:
    """``DROP TABLE IF EXISTS "local_tokens"``."""
    return user_drop_table(dialect, table="local_tokens")


def password_auths_drop(dialect: PostgresDialect) -> DropTableStatement:
    """``DROP TABLE IF EXISTS "password_auths"``."""
    return user_drop_table(dialect, table="password_auths")


def users_drop(dialect: PostgresDialect) -> DropTableStatement:
    """``DROP TABLE IF EXISTS "users"``."""
    return user_drop_table(dialect, table="users")


__all__ = [
    "ix_local_tokens_user",
    "local_tokens_drop",
    "local_tokens_table",
    "password_auths_drop",
    "password_auths_table",
    "users_drop",
    "users_table",
]
