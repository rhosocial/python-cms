# src/rhosocial/cms/models/impl/postgres/queries/identity.py
"""Named queries for the standalone identity tables, delegated to the library.

The tables ``users``, ``user_infos``, ``password_auths`` and ``local_tokens``
belong to ``rhosocial.user``: their declarations live in its models and its own
named queries render them. This module adds no second definition -- each
function calls the library's named query for the same table -- it only gives
the tables the dotted path the CMS provisioning plan needs, because the plan's
entries carry no parameters while the library's ``create_table`` takes the table
name.

Every function takes ``schema`` and hands it to the library, so the statement
names the deployment's namespace itself (``CREATE TABLE "cms"."users"``) and
every foreign key follows it (``REFERENCES "cms"."users"``). That is the
library's own qualification, not a second copy of it: without the argument the
statement stays unqualified, exactly as before. Content statements are still
unqualified; only the identity tables, whose declarations are the library's,
are qualified here.

The capability modules are imported here, not at the package level, because
importing them is what registers their tables (:data:`rhosocial.user._sources`).
"""

from __future__ import annotations

import rhosocial.user.models.identity.password  # noqa: F401  (registers password_auths)
import rhosocial.user.models.identity.profile  # noqa: F401  (registers user_infos)
import rhosocial.user.models.identity.token  # noqa: F401  (registers local_tokens)
from rhosocial.activerecord.backend.expression import (
    CreateIndexStatement,
    CreateTableStatement,
    DropTableStatement,
)
from rhosocial.activerecord.backend.impl.postgres.dialect import PostgresDialect
from rhosocial.user.models.impl.postgres.schema import create_index as user_create_index
from rhosocial.user.models.impl.postgres.schema import create_table as user_create_table
from rhosocial.user.models.impl.postgres.schema import drop_table as user_drop_table

from .....tables import IX_LOCAL_TOKENS_USER, IX_USER_INFOS_STATUS


def users_table(dialect: PostgresDialect, schema: str | None = None) -> CreateTableStatement:
    """The identity library's ``users`` table."""
    return user_create_table(dialect, table="users", if_not_exists=True, schema=schema)


def user_infos_table(dialect: PostgresDialect, schema: str | None = None) -> CreateTableStatement:
    """The identity library's ``user_infos`` table (cascades from ``users``)."""
    return user_create_table(dialect, table="user_infos", if_not_exists=True, schema=schema)


def password_auths_table(
    dialect: PostgresDialect, schema: str | None = None
) -> CreateTableStatement:
    """The identity library's ``password_auths`` table (cascades from ``users``)."""
    return user_create_table(dialect, table="password_auths", if_not_exists=True, schema=schema)


def local_tokens_table(dialect: PostgresDialect, schema: str | None = None) -> CreateTableStatement:
    """The identity library's ``local_tokens`` table (cascades from ``users``)."""
    return user_create_table(dialect, table="local_tokens", if_not_exists=True, schema=schema)


def ix_local_tokens_user(
    dialect: PostgresDialect, schema: str | None = None
) -> CreateIndexStatement:
    """The identity library's ``idx_local_tokens_user`` index.

    The library declares the index without ``IF NOT EXISTS`` (its own migration
    runs once). The CMS plan is re-applied over a live schema, so the statement
    is marked idempotent here rather than rebuilt: the columns, the table and
    the name stay the library's.
    """
    statement = user_create_index(
        dialect, table="local_tokens", index=IX_LOCAL_TOKENS_USER, schema=schema
    )
    statement.if_not_exists = True
    return statement


def ix_user_infos_status(
    dialect: PostgresDialect, schema: str | None = None
) -> CreateIndexStatement:
    """The identity library's ``idx_user_infos_status`` index.

    Declared like the token index: the library's name and column, re-applied
    idempotently by the CMS plan.
    """
    statement = user_create_index(
        dialect, table="user_infos", index=IX_USER_INFOS_STATUS, schema=schema
    )
    statement.if_not_exists = True
    return statement


def local_tokens_drop(dialect: PostgresDialect, schema: str | None = None) -> DropTableStatement:
    """``DROP TABLE IF EXISTS "local_tokens"``."""
    return user_drop_table(dialect, table="local_tokens", schema=schema)


def password_auths_drop(dialect: PostgresDialect, schema: str | None = None) -> DropTableStatement:
    """``DROP TABLE IF EXISTS "password_auths"``."""
    return user_drop_table(dialect, table="password_auths", schema=schema)


def user_infos_drop(dialect: PostgresDialect, schema: str | None = None) -> DropTableStatement:
    """``DROP TABLE IF EXISTS "user_infos"``."""
    return user_drop_table(dialect, table="user_infos", schema=schema)


def users_drop(dialect: PostgresDialect, schema: str | None = None) -> DropTableStatement:
    """``DROP TABLE IF EXISTS "users"``."""
    return user_drop_table(dialect, table="users", schema=schema)


__all__ = [
    "ix_local_tokens_user",
    "ix_user_infos_status",
    "local_tokens_drop",
    "local_tokens_table",
    "password_auths_drop",
    "password_auths_table",
    "user_infos_drop",
    "user_infos_table",
    "users_drop",
    "users_table",
]
