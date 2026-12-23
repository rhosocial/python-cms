# src/rhosocial/cms/models/base.py
"""Shared base of the CMS row models.

The models own the Python side of the tables (fields, types, hooks); the SQL
side lives in :mod:`rhosocial.cms.schema`. Models are deliberately unqualified:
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
    """Serialise JSONB-bound fields into the JSON text PostgreSQL receives.

    A ``prepare_save_data`` hook rather than a validator: the value has to be
    written in the same statement as the field it comes from, and the hook also
    covers bulk inserts, which never pass through the single-row insert path.
    Subclasses name their JSONB columns in ``__jsonb_fields__``.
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
