# src/rhosocial/cms/inputs.py
"""Protocol-neutral input models.

Validation lives here, in the Pydantic models, never in an Action (project
rule 13). No model has a field naming the caller: identity is a property of the
credential and reaches an action through ``ActionContext`` (project rule 1).
"""

from __future__ import annotations

from typing import Any, TypeVar, cast
from uuid import UUID

from pydantic import Field
from rhosocial.agentplane.extras.pydantic import PydanticInput

InputT = TypeVar("InputT", bound="CmsInput")


class CmsInput(PydanticInput):
    """Base of every CMS input model.

    Adds ``coerce`` to the framework's Pydantic contract: machine shells parse
    the model before building the context, while the web shell leaves the raw
    mapping in ``ctx.input``. Either shape is accepted -- the model still owns
    every rule, the action only names the model it expects.
    """

    @classmethod
    def coerce(cls: type[InputT], value: Any) -> InputT:
        """Return ``value`` as this model, parsing a raw mapping if needed."""
        if isinstance(value, cls):
            return value
        return cast(InputT, cls.from_protocol_data(value or {}))


class DocumentGetInput(CmsInput):
    """Input of ``document.get``: which document to read."""

    document_id: UUID = Field(description="The document to read.")
