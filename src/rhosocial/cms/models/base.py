# src/rhosocial/cms/models/base.py
"""Shared base of the CMS row models.

The models own the Python side of the tables (fields, types, hooks); the SQL
side lives in :mod:`rhosocial.cms.schema`. Every model is schema-qualified so a
statement can never land in the connection's default schema.
"""

from __future__ import annotations

import json
from typing import Any, ClassVar

from rhosocial.activerecord.interface.update import IDataPreparationBehavior
from rhosocial.activerecord.model import AsyncActiveRecord

from ..tables import SCHEMA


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
    """Base of every CMS table row: all of them live in the ``cms`` schema.

    The CMS first release runs on the async track only (FastAPI + MCP), so the
    row models are async; a synchronous twin arrives with the CLI surface.
    """

    @classmethod
    def schema_name(cls) -> str:
        """Every CMS table is schema-qualified, never resolved by search_path."""
        return SCHEMA
