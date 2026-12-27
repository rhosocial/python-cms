# scripts/rebuild_schema.py
"""Rebuild one CMS schema from the provisioning plan.

This is a deployment step, never runtime code: the application does not import
this script, and the DDL it runs is the same ordered plan the deployment uses
(:mod:`rhosocial.cms.schema.plan`). The script adds only the order of
operations -- drop the tables children-first, then create schema and tables in
one transaction -- and the connection's ``search_path``, which the unqualified
content statements rely on.

Usage, from the repository root:

    $env:PYTHONPATH = "src"
    python scripts/rebuild_schema.py                      # print the plan
    python scripts/rebuild_schema.py --print-sql           # print every statement
    python scripts/rebuild_schema.py --confirm             # apply it

Every target field defaults to the deployment's environment
(``<BRAND>_CMS_DB_*``, ``<BRAND>`` from ``APP_BRAND`` and ``RHOSOCIAL`` by
default); each field can be overridden on the command line. The pgvector
extension is a deployment prerequisite (it needs a superuser) and is ensured
before the plan runs; ``pg_trgm`` is part of the plan.

The whole rebuild is one transaction: PostgreSQL DDL is transactional, so a
failure leaves the previous schema exactly as it was. That makes the script
safe for the milestone rebuild of a live schema as well as for a development
database, where dropping data is the point.
"""

from __future__ import annotations

import argparse
import os
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

import psycopg
from psycopg import sql
from rhosocial.activerecord.backend.impl.postgres.dialect import PostgresDialect

from rhosocial.cms.schema import CmsSchema

#: Namespaces PostgreSQL owns; rebuilding one of them is never intended.
RESERVED_SCHEMAS: frozenset[str] = frozenset(
    {"public", "pg_catalog", "information_schema", "pg_toast"}
)

#: The extension whose type the embedding table declares. It is not part of
#: the plan because installing it needs a superuser, so a deployment does it.
PREREQUISITE_EXTENSIONS: tuple[str, ...] = ("vector",)


class Console:
    """Line output of a deployment command."""

    def line(self, text: str = "") -> None:
        sys.stdout.write(f"{text}\n")
        sys.stdout.flush()


@dataclass(frozen=True)
class DatabaseEnvironment:
    """The deployment's database settings, under its brand prefix."""

    values: Mapping[str, str]
    brand: str

    @classmethod
    def of(cls, values: Mapping[str, str]) -> DatabaseEnvironment:
        return cls(values=values, brand=values.get("APP_BRAND", "RHOSOCIAL").upper())

    def text(self, field: str, default: str = "") -> str:
        return self.values.get(f"{self.brand}_CMS_DB_{field}", default)

    def integer(self, field: str, default: int) -> int:
        return int(self.text(field, str(default)))


@dataclass(frozen=True)
class RebuildTarget:
    """Where the plan is applied: one database and one schema in it."""

    host: str
    port: int
    database: str
    user: str
    password: str
    schema: str
    sslmode: str

    @classmethod
    def from_values(
        cls,
        values: Mapping[str, str],
        overrides: argparse.Namespace,
    ) -> RebuildTarget:
        """Read the deployment's environment, then apply command-line overrides."""
        environment = DatabaseEnvironment.of(values)
        target = cls(
            host=overrides.host or environment.text("HOST", "127.0.0.1"),
            port=overrides.port or environment.integer("PORT", 5432),
            database=overrides.database or environment.text("NAME", "cms_db"),
            user=overrides.user or environment.text("USER", "postgres"),
            password=(
                overrides.password
                if overrides.password is not None
                else environment.text("PASSWORD")
            ),
            schema=overrides.schema or environment.text("SCHEMA", "cms"),
            sslmode=overrides.sslmode or environment.text("SSLMODE", "prefer"),
        )
        target.check()
        return target

    def check(self) -> None:
        """Refuse the namespaces PostgreSQL owns, before any connection."""
        if self.schema.lower() in RESERVED_SCHEMAS or self.schema.lower().startswith("pg_"):
            raise ValueError(f"refusing to rebuild reserved schema {self.schema!r}")

    def describe(self) -> str:
        return f"{self.host}:{self.port}/{self.database} schema {self.schema}"

    def connect(self, *, autocommit: bool = False) -> psycopg.Connection:
        return psycopg.connect(
            host=self.host,
            port=self.port,
            dbname=self.database,
            user=self.user,
            password=self.password or None,
            sslmode=self.sslmode,
            autocommit=autocommit,
            connect_timeout=15,
        )


class SchemaRebuild:
    """The provisioning plan applied to one :class:`RebuildTarget`."""

    def __init__(self, target: RebuildTarget) -> None:
        self._target = target

    def dialect(self, connection: psycopg.Connection) -> PostgresDialect:
        """The server's own dialect, so statements render for its version."""
        with connection.cursor() as cursor:
            cursor.execute("SHOW server_version")
            row = cursor.fetchone()
        if row is None:
            raise RuntimeError("SHOW server_version returned no row")
        major, minor = str(row[0]).split(" ", 1)[0].split(".")[:2]
        return PostgresDialect(version=(int(major), int(minor), 0))

    def drops(self, dialect: PostgresDialect) -> tuple[tuple[str, tuple[object, ...]], ...]:
        return CmsSchema.drop_statements(dialect)

    def creates(self, dialect: PostgresDialect) -> tuple[tuple[str, tuple[object, ...]], ...]:
        return CmsSchema.create_statements(dialect, self._target.schema)

    def plan(self, dialect: PostgresDialect) -> tuple[int, int]:
        return len(self.drops(dialect)), len(self.creates(dialect))

    def write_statements(self, dialect: PostgresDialect, console: Console) -> None:
        for statement, params in self.drops(dialect):
            console.line(f"DROP   {statement}  {params or ''}")
        for statement, params in self.creates(dialect):
            console.line(f"CREATE {statement}  {params or ''}")

    def apply(self, dialect: PostgresDialect) -> int:
        """Run the whole rebuild in one transaction and return the table count."""
        drop_statements = self.drops(dialect)
        create_statements = self.creates(dialect)
        with self._target.connect() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    sql.SQL("SET LOCAL search_path TO {}, public").format(
                        sql.Identifier(self._target.schema)
                    )
                )
                for extension in PREREQUISITE_EXTENSIONS:
                    cursor.execute(
                        sql.SQL("CREATE EXTENSION IF NOT EXISTS {}").format(
                            sql.Identifier(extension)
                        )
                    )
                for statement, params in drop_statements:
                    self.execute_one(cursor, statement, params)
                for statement, params in create_statements:
                    self.execute_one(cursor, statement, params)
            with connection.cursor() as cursor:
                cursor.execute(
                    "SELECT count(*) FROM information_schema.tables WHERE table_schema = %s",
                    (self._target.schema,),
                )
                row = cursor.fetchone()
                if row is None:
                    raise RuntimeError("the table count query returned no row")
                tables = int(row[0])
        return tables

    @staticmethod
    def execute_one(
        cursor: psycopg.Cursor,
        statement: str,
        params: Sequence[object],
    ) -> None:
        if params:
            cursor.execute(statement, params)
        else:
            cursor.execute(statement)


class RebuildCommand:
    """The command line: check the target, then plan, print or apply."""

    #: What the command does, for ``--help``.
    DESCRIPTION: str = "Rebuild one CMS schema from the provisioning plan."

    @classmethod
    def run(cls, argv: Sequence[str] | None = None, console: Console | None = None) -> int:
        output = console or Console()
        parser = argparse.ArgumentParser(description=cls.DESCRIPTION)
        parser.add_argument(
            "--confirm",
            action="store_true",
            help="apply the plan, not just print it",
        )
        parser.add_argument("--print-sql", action="store_true", help="print every statement")
        parser.add_argument("--host")
        parser.add_argument("--port", type=int)
        parser.add_argument("--database")
        parser.add_argument("--user")
        parser.add_argument("--password")
        parser.add_argument("--schema")
        parser.add_argument("--sslmode")
        parser.add_argument(
            "--dialect-version",
            type=int,
            help="render for this server major version instead of reading it from the server",
        )
        arguments = parser.parse_args(argv)

        try:
            target = RebuildTarget.from_values(os.environ, arguments)
        except ValueError as error:
            output.line(f"error: {error}")
            return 2

        rebuild = SchemaRebuild(target)
        output.line(f"target: {target.describe()}")

        if arguments.confirm:
            with target.connect() as connection:
                confirmed_dialect = rebuild.dialect(connection)
            drop_count, create_count = rebuild.plan(confirmed_dialect)
            output.line(f"plan: {drop_count} drops, {create_count} creates")
            if arguments.print_sql:
                rebuild.write_statements(confirmed_dialect, output)
            tables = rebuild.apply(confirmed_dialect)
            output.line(f"done: {tables} tables in schema {target.schema}")
            return 0

        if arguments.dialect_version is not None:
            dialect: PostgresDialect = PostgresDialect(version=(arguments.dialect_version, 0, 0))
        else:
            with target.connect() as connection:
                dialect = rebuild.dialect(connection)
        drop_count, create_count = rebuild.plan(dialect)
        output.line(
            f"plan: {drop_count} drops, {create_count} creates (not applied; pass --confirm)"
        )
        if arguments.print_sql:
            rebuild.write_statements(dialect, output)
        return 0


if __name__ == "__main__":
    raise SystemExit(RebuildCommand.run())
