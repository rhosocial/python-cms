# tests/test_document_get.py
"""The ``document.get`` action contract and the domain/row mapping.

The action runs against the in-memory port, so nothing here needs a database;
the mapping tests exercise both directions of every row pair directly.
"""

from __future__ import annotations

from uuid import UUID

import pytest
from rhosocial.agentplane.context import ActionContext
from rhosocial.agentplane.errors import ValidationError as AgentplaneValidationError
from rhosocial.agentplane.security.base import Principal
from rhosocial.agentplane.surfaces.async_ import abare_surface
from rhosocial.agentplane.views import render_view
from support import Blocks, Documents, Identifiers, Suggestions, Times, Versions

from rhosocial.cms.controllers import DocumentsController
from rhosocial.cms.domain import BlockList, Suggestion
from rhosocial.cms.errors import DocumentNotFoundError
from rhosocial.cms.inputs import DocumentGetInput
from rhosocial.cms.repositories import (
    DocumentDetail,
    DocumentRowMapper,
    InMemoryCollectionRepository,
    InMemoryDocumentRepository,
    InMemorySearchRepository,
    InMemorySiteRouteRepository,
    InMemoryTagRepository,
)
from rhosocial.cms.services import (
    Clock,
    DocumentService,
    SearchService,
    SiteRouteService,
    TagService,
)
from rhosocial.cms.site import SiteConfig
from rhosocial.cms.views import DocumentDetailView


def build_controller(repository: InMemoryDocumentRepository | None = None) -> DocumentsController:
    """The document controller over an in-memory port."""
    documents = repository or InMemoryDocumentRepository()
    clock = Clock()
    tags = InMemoryTagRepository()
    tag_service = TagService(tags, documents, clock)
    return DocumentsController(
        DocumentService(
            documents,
            InMemoryCollectionRepository(),
            clock,
            tag_service,
        ),
        SiteConfig(base_url="http://testserver", title="Test CMS"),
        tag_service,
        SearchService(InMemorySearchRepository(), clock),
        SiteRouteService(InMemorySiteRouteRepository(), documents, clock),
    )


class Fixtures:
    """Deterministic aggregates for the action and mapping tests."""

    @staticmethod
    def detail() -> DocumentDetail:
        """A document whose head is its first version."""
        document = Documents.draft(
            head_version_id=Identifiers.VERSION_1,
            revision=1,
            updated_at=Times.EDIT,
        )
        version = Versions.first(document=document, blocks=Blocks.single())
        return DocumentDetail(document=document, head=version)

    @staticmethod
    def suggestion() -> Suggestion:
        """An open suggestion anchored to the first version."""
        return Suggestions.open(
            document=Documents.draft(),
            base_version_id=Identifiers.VERSION_1,
        )

    @staticmethod
    def context(payload: object) -> ActionContext:
        """A request context carrying the caller's identity and the input."""
        return ActionContext(
            identity=Principal(
                subject="author",
                scopes=frozenset({"cms.documents:read"}),
            ),
            input=payload,
        )


class TestDocumentGetSpec:
    """What the ActionSpec declares is the contract every surface generates."""

    def test_the_document_group_declares_its_slice(self) -> None:
        controller = build_controller()
        assert {spec.id for spec in controller.actions} == {
            "document.get",
            "document.narration",
            "document.create",
            "document.list",
            "document.version",
            "document.versions",
            "document.diff",
            "document.restore",
            "document.share",
            "document.tags",
            "document.section",
            "document.create_draft",
            "search.query",
            "search.suggest",
            "tag.cleanup",
            "tag.list",
            "tag.merge",
            "tag.rename",
            "tag.update",
            "site.route.bind",
            "site.route.list",
            "site.route.unbind",
        }

    def test_the_spec_is_the_protocol_neutral_contract(self) -> None:
        controller = build_controller()
        spec = next(spec for spec in controller.actions if spec.id == "document.get")
        assert spec.track == "async"
        assert spec.effect == "read"
        assert spec.scopes == frozenset({"cms.documents:read"})
        assert spec.input is DocumentGetInput
        assert spec.output is DocumentDetailView
        assert spec.surfaces == frozenset({"rest", "mcp"})
        assert spec.rest is not None
        assert spec.rest.path == "/documents/{document_id}"
        assert spec.rest.method == "GET"
        assert spec.mcp is not None
        assert spec.mcp.tool == "cms_documents_get"

    def test_identity_is_not_an_input_field(self) -> None:
        schema = DocumentGetInput.protocol_schema()
        properties = schema["properties"]
        assert set(properties) == {"document_id"}
        assert "user_id" not in properties
        assert "tenant_id" not in properties


class TestDocumentGetAction:
    """The action's behaviour with the in-memory repository."""

    async def test_returns_the_document_and_its_head_version(self) -> None:
        repository = InMemoryDocumentRepository([Fixtures.detail()])
        controller = build_controller(repository)
        view = await controller.run(
            "document.get",
            Fixtures.context(DocumentGetInput(document_id=Identifiers.DOCUMENT)),
            surface=abare_surface(),
        )
        assert isinstance(view, DocumentDetailView)
        assert view.document.id == Identifiers.DOCUMENT
        assert view.document.locale == "en"
        assert view.document.revision == 1
        assert view.head is not None
        assert view.head.id == Identifiers.VERSION_1
        assert view.head.version_no == 1
        assert view.head.blocks == Blocks.single()

    async def test_the_envelope_renders_as_plain_data(self) -> None:
        repository = InMemoryDocumentRepository([Fixtures.detail()])
        controller = build_controller(repository)
        view = await controller.run(
            "document.get",
            Fixtures.context(DocumentGetInput(document_id=Identifiers.DOCUMENT)),
            surface=abare_surface(),
        )
        rendered = render_view(view)
        assert rendered["document"]["slug"] == "getting-started"
        assert rendered["document"]["tags"] == []
        assert rendered["head"]["blocks"][0]["type"] == "paragraph"

    async def test_accepts_a_raw_mapping_as_input(self) -> None:
        repository = InMemoryDocumentRepository([Fixtures.detail()])
        controller = build_controller(repository)
        view = await controller.run(
            "document.get",
            Fixtures.context({"document_id": str(Identifiers.DOCUMENT)}),
            surface=abare_surface(),
        )
        assert isinstance(view, DocumentDetailView)
        assert view.document.id == Identifiers.DOCUMENT

    async def test_unknown_document_is_a_domain_error(self) -> None:
        controller = build_controller()
        missing = UUID("018f4a1e-0000-7000-8000-00000000ffff")
        with pytest.raises(DocumentNotFoundError) as caught:
            await controller.run(
                "document.get",
                Fixtures.context(DocumentGetInput(document_id=missing)),
                surface=abare_surface(),
            )
        assert caught.value.document_id == missing
        assert caught.value.code == "document_not_found"

    def test_input_rejects_an_unknown_field(self) -> None:
        with pytest.raises(AgentplaneValidationError):
            DocumentGetInput.from_protocol_data(
                {
                    "document_id": str(Identifiers.DOCUMENT),
                    "user_id": "someone-else",
                }
            )

    def test_input_requires_the_document_id(self) -> None:
        with pytest.raises(AgentplaneValidationError):
            DocumentGetInput.from_protocol_data({})

    def test_coerce_passes_a_parsed_model_through(self) -> None:
        request = DocumentGetInput(document_id=Identifiers.DOCUMENT)
        assert DocumentGetInput.coerce(request) is request


class TestRowMapping:
    """Both directions of every domain/row pair, without a database."""

    def test_document_round_trip(self) -> None:
        document = Documents.draft(
            head_version_id=Identifiers.VERSION_1,
            revision=1,
            updated_at=Times.EDIT,
        )
        row = DocumentRowMapper.from_document(document)
        assert row.schema_name() is None
        assert row.table_name() == "documents"
        assert DocumentRowMapper.to_document(row) == document

    def test_version_round_trip(self) -> None:
        version = Versions.first(document=Documents.draft())
        row = DocumentRowMapper.from_version(version)
        assert row.schema_name() is None
        assert row.table_name() == "document_versions"
        assert row.block_schema_version == 2
        assert DocumentRowMapper.to_version(row) == version
        assert DocumentRowMapper.to_version(row).block_schema_version == 2

    def test_a_legacy_version_row_still_reads_as_schema_one(self) -> None:
        version = Versions.first(document=Documents.draft())
        row = DocumentRowMapper.from_version(version)
        row.block_schema_version = 1
        row.blocks = [{"id": "b1", "type": "paragraph", "text": "Old."}]
        restored = DocumentRowMapper.to_version(row)
        assert restored.block_schema_version == 1
        assert restored.blocks == BlockList.model_validate(
            [{"id": "b1", "type": "paragraph", "text": "Old."}]
        )

    def test_suggestion_round_trip(self) -> None:
        suggestion = Fixtures.suggestion()
        row = DocumentRowMapper.from_suggestion(suggestion)
        assert row.schema_name() is None
        assert row.table_name() == "suggestions"
        assert DocumentRowMapper.to_suggestion(row) == suggestion
