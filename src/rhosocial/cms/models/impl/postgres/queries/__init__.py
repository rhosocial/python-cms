# src/rhosocial/cms/models/impl/postgres/queries/__init__.py
"""The CMS schema as named queries, one provisioning statement each.

Every module here holds module-level functions whose first parameter is the
PostgreSQL dialect and whose result is one typed DDL expression. They are the
single definition of the schema: a deployment applies them with the backend
CLI (``named-expression <module.path>``), and the tests reuse them through
:func:`rhosocial.activerecord.backend.named_expression.resolve_named_expression`
instead of restating the DDL.
:mod:`rhosocial.cms.models.impl.postgres.migration` gives the order.

The functions are module-level because that is how the backend CLI discovers
named queries; the declarations they delegate to stay in this directory's
modules (one per table) as objects.
"""

from __future__ import annotations
