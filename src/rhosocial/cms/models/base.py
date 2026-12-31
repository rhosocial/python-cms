# src/rhosocial/cms/models/base.py
"""Shared base of the CMS row models.

The models own the Python side of the tables (fields, types, hooks); the SQL
side lives in :mod:`rhosocial.cms.models.impl.postgres.schema`, beside them in
the one vendor directory. Models are deliberately unqualified:
which PostgreSQL schema a deployment uses is a connection concern
(``CMS_DB_SCHEMA`` → the connection's ``default_schema``), not a property of
the model. The backend resolves an object's effective schema as the model's
declared schema, else the connection default, else nothing (PostgreSQL's own
``search_path``); it never changes the session's ``search_path``.
"""

from __future__ import annotations

import json
from typing import Any, ClassVar

from rhosocial.activerecord.interface.update import IDataPreparationBehavior
from rhosocial.activerecord.model import AsyncActiveRecord


class JsonbFieldsMixin(IDataPreparationBehavior):
    """Serialise JSONB-bound fields into the JSON text the driver receives.

    The driver on this deployment cannot adapt a ``dict`` for a bound
    parameter, so the value is written as JSON text and PostgreSQL parses it
    into ``jsonb``. Known open issue: the stored value comes back as a JSON
    *string* for some paths (double encoding), which breaks SQL predicates
    over the column; that is tracked separately, not silently worked around.
    """

    __jsonb_fields__: ClassVar[tuple[str, ...]] = ()

    def prepare_save_data(self, data: dict[str, Any], is_new: bool) -> dict[str, Any]:
        for name in self.__jsonb_fields__:
            value = data.get(name)
            if isinstance(value, (dict, list)):
                data[name] = json.dumps(value, ensure_ascii=False)
        return data


class CmsRowModel(AsyncActiveRecord):
    """Base of every CMS table row.

    No schema is declared here: the row models are unqualified, and the
    deployment's schema arrives with the connection as its ``default_schema``
    (never as a session ``search_path``). The CMS first release runs on the
    async track only (FastAPI + MCP), so the row models are async; a
    synchronous twin arrives with the CLI surface.
    """
