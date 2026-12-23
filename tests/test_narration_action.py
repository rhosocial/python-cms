# tests/test_narration_action.py
"""The ``document.narration`` action: a version projected to its spoken plan.

It runs over the in-memory port, so nothing here needs a database. The plan
itself is covered by tests/test_narration.py; these tests pin the action's
contract (REST only, read scope, audience filtering) and the view projection.
"""

from __future__ import annotations

import pytest
from rhosocial.agentplane.context import ActionContext
from rhosocial.agentplane.security.base import Principal
from rhosocial.agentplane.surfaces.async_ import abare_surface
from support import Identifiers
from test_document_get import Fixtures, build_controller

from rhosocial.cms.domain import DocumentEditor, VersionHistory
from rhosocial.cms.errors import DocumentNotFoundError, VersionNotFoundError
from rhosocial.cms.inputs import DocumentNarrationInput
from rhosocial.cms.repositories import InMemoryDocumentRepository
from rhosocial.cms.views import NarrationView


def context(payload: object, *, subject: str = "author") -> ActionContext:
    """A request context carrying the caller's identity and the input."""
    return ActionContext(
        identity=Principal(subject=subject, scopes=frozenset({"cms.documents:read"})),
        input=payload,
    )


def repository() -> InMemoryDocumentRepository:
    """One document whose detail and editor agree, as the container builds them."""
    detail = Fixtures.detail()
    return InMemoryDocumentRepository(
        details=[detail],
        editors=[
            DocumentEditor(
                document=detail.document,
                history=VersionHistory(
                    document_id=detail.document.id,
                    versions=(detail.head,),
                ),
            )
        ],
    )


class TestNarrationSpec:
    def test_it_is_rest_only_and_reads_documents(self) -> None:
        controller = build_controller()
        spec = next(spec for spec in controller.actions if spec.id == "document.narration")

        assert spec.track == "async"
        assert spec.effect == "read"
        assert spec.scopes == frozenset({"cms.documents:read"})
        assert spec.input is DocumentNarrationInput
        assert spec.output is NarrationView
        assert spec.surfaces == frozenset({"rest"})
        assert spec.mcp is None
        assert spec.rest is not None
        assert spec.rest.path == "/documents/{document_id}/narration"
        assert spec.rest.method == "GET"

    def test_the_version_is_optional_and_identity_is_not_an_input(self) -> None:
        schema = DocumentNarrationInput.protocol_schema()

        assert set(schema["properties"]) == {"document_id", "version_id"}
        assert "user_id" not in schema["properties"]
        assert "tenant_id" not in schema["properties"]


class TestNarrationAction:
    async def test_the_head_is_spoken_by_default(self) -> None:
        controller = build_controller(repository())
        view = await controller.run(
            "document.narration",
            context(DocumentNarrationInput(document_id=Identifiers.DOCUMENT)),
            surface=abare_surface(),
        )

        assert isinstance(view, NarrationView)
        assert view.version_id == Identifiers.VERSION_1
        assert view.language == "en"
        assert view.audio is None
        assert [segment.text for segment in view.plan.segments] == ["Hello, reader."]
        assert view.plan.segments[0].start == 0
        assert view.plan.segments[0].end == len("Hello, reader.")
        assert view.plan.total_chars == len("Hello, reader.")
        assert view.plan.truncated is False

    async def test_an_explicit_version_is_read_from_the_history(self) -> None:
        controller = build_controller(repository())
        view = await controller.run(
            "document.narration",
            context(
                DocumentNarrationInput(
                    document_id=Identifiers.DOCUMENT,
                    version_id=Identifiers.VERSION_1,
                )
            ),
            surface=abare_surface(),
        )

        assert view.version_id == Identifiers.VERSION_1

    async def test_an_unknown_version_is_refused(self) -> None:
        controller = build_controller(repository())
        with pytest.raises(VersionNotFoundError):
            await controller.run(
                "document.narration",
                context(
                    DocumentNarrationInput(
                        document_id=Identifiers.DOCUMENT,
                        version_id=Identifiers.VERSION_2,
                    )
                ),
                surface=abare_surface(),
            )

    async def test_a_document_the_viewer_may_not_see_is_absent(self) -> None:
        controller = build_controller(repository())
        with pytest.raises(DocumentNotFoundError):
            await controller.run(
                "document.narration",
                context(DocumentNarrationInput(document_id=Identifiers.DOCUMENT), subject="bob"),
                surface=abare_surface(),
            )
