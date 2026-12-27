# scripts/deploy_support.py
"""Shared pieces of the deployment commands: target, console and dialect.

Both ``rebuild_schema.py`` and ``backup_schema.py`` are deployment steps, not
runtime code. They read the same ``<BRAND>_CMS_DB_*`` environment, refuse the
namespaces PostgreSQL owns, and render against the server's own dialect; this
module holds those parts once so neither command restates the other.
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Mapping

import psycopg
from rhosocial.activerecord.backend.impl.postgres.dialect import PostgresDialect

#: Namespaces PostgreSQL owns; rebuilding or restoring one is never intended.
RESERVED_SCHEMAS: frozenset[str] = frozenset(
    {"public", "pg_catalog", "information_schema", "pg_toast"}
)


class Console:
    """Line output of a deployment command."""

    def line(self, text: str = "") -> None:
        sys.stdout.write(f"{text}\n")
        sys.stdout.flush()


class DatabaseEnvironment:
    """The deployment's database settings, under its brand prefix."""

    def __init__(self, values: Mapping[str, str], brand: str) -> None:
        self._values = values
        self._brand = brand

    @classmethod
    def of(cls, values: Mapping[str, str]) -> DatabaseEnvironment:
        return cls(values, values.get("APP_BRAND", "RHOSOCIAL").upper())

    def text(self, field: str, default: str = "") -> str:
        return self._values.get(f"{self._brand}_CMS_DB_{field}", default)

    def integer(self, field: str, default: int) -> int:
        return int(self.text(field, str(default)))


class DeploymentTarget:
    """Where a deployment command applies: one database and one schema."""

    def __init__(
        self,
        *,
        host: str,
        port: int,
        database: str,
        user: str,
        password: str,
        schema: str,
        sslmode: str,
    ) -> None:
        self.host = host
        self.port = port
        self.database = database
        self.user = user
        self.password = password
        self.schema = schema
        self.sslmode = sslmode

    @classmethod
    def from_values(
        cls,
        values: Mapping[str, str],
        overrides: argparse.Namespace,
    ) -> DeploymentTarget:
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
        if self.schema.lower() in RESERVED_SCHEMAS or self.schema.lower().startswith("pg_"):
            raise ValueError(f"refusing to use reserved schema {self.schema!r}")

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


class ServerDialect:
    """The server's own dialect, so statements render for its version."""

    @classmethod
    def detect(cls, connection: psycopg.Connection) -> PostgresDialect:
        with connection.cursor() as cursor:
            cursor.execute("SHOW server_version")
            row = cursor.fetchone()
        if row is None:
            raise RuntimeError("SHOW server_version returned no row")
        major, minor = str(row[0]).split(" ", 1)[0].split(".")[:2]
        return PostgresDialect(version=(int(major), int(minor), 0))
