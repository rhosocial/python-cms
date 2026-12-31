# src/rhosocial/cms/models/impl/__init__.py
"""Vendor implementations of the model layer.

The row models in :mod:`rhosocial.cms.models` are the vendor-neutral half of
the ActiveRecord side: fields, types and hooks, with no vendor type in them.
The half that a vendor decides -- a table's columns, constraints and indexes,
rendered as that vendor's typed DDL -- lives in a directory named after the
vendor, and one vendor is one such directory. PostgreSQL is the only one this
release implements (:mod:`rhosocial.cms.models.impl.postgres`); another vendor
would be a sibling package here, with its own declarations, and would not change
the models or the protocol layers.
"""
