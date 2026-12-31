# src/rhosocial/cms/models/impl/postgres/queries/schema.py
"""Named query that creates the CMS namespace.

One provisioning statement, resolved by the backend CLI from its dotted path.
"""

from __future__ import annotations

from rhosocial.activerecord.backend.expression import CreateSchemaStatement
from rhosocial.activerecord.backend.expression.objects import Schema
from rhosocial.activerecord.backend.impl.postgres.dialect import PostgresDialect


def cms_schema(dialect: PostgresDialect, schema: str) -> CreateSchemaStatement:
    """``CREATE SCHEMA IF NOT EXISTS <schema>`` for the deployment's namespace.

    ``schema`` is the deployment's ``CMS_DB_SCHEMA`` and is required: the CLI
    supplies it with ``--param schema=<value>``.
    """
    return CreateSchemaStatement(
        dialect,
        Schema(dialect, schema),
        if_not_exists=True,
    )
