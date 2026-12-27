# tests/test_tags.py
"""The tag vocabulary, its rules and its document memberships.

The repository/service half runs against a real SQLite backend through the same
ActiveRecord stack production uses, so the mapping, the compatibility mirror and
the "no version for a classification change" rule are exercised as they
actually behave. No PostgreSQL is involved: the mapping's constraints are the
DDL tests' job (``tests/test_content_schema.py``).
"""

from __future__ import annotations

import xml.etree.ElementTree as ET
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from pydantic import HttpUrl, ValidationError
from rhosocial.agentplane.context import ActionContext
from rhosocial.agentplane.security.base import Principal as FrameworkPrincipal
from rhosocial.agentplane.surfaces.async_ import abare_surface
from sqlite_support import SqliteEnvironment

from rhosocial.cms.adapters.feed import FeedChannel, FeedEntry, FeedFormat, FeedRenderer
from rhosocial.cms.container import Repositories
from rhosocial.cms.controllers import DocumentsController
from rhosocial.cms.domain import (
    BlockList,
    Document,
    ParagraphBlock,
    Tag,
    TagRules,
    TextNode,
    Viewer,
    Visibility,
)
from rhosocial.cms.errors import (
    DocumentNotFoundError,
    RevisionConflictError,
    TagLimitError,
    TagNameConflictError,
    TagNotFoundError,
    TagStateError,
)
from rhosocial.cms.inputs import (
    DocumentCreateInput,
    DocumentTagsInput,
    TagListInput,
    TagMergeInput,
    TagRenameInput,
)
from rhosocial.cms.models import DocumentModel, DocumentTagModel, TagModel
from rhosocial.cms.repositories import (
    ActiveRecordCollectionMemberRepository,
    ActiveRecordCollectionRepository,
    ActiveRecordDocumentRepository,
    ActiveRecordDraftRepository,
    ActiveRecordPublicationRepository,
    ActiveRecordSuggestionRepository,
    ActiveRecordTagRepository,
    DocumentRepository,
    InMemorySearchRepository,
    InMemorySiteRouteRepository,
    TagRepository,
)
from rhosocial.cms.services import (
    Clock,
    DocumentService,
    SearchService,
    SiteRouteService,
    TagService,
)
from rhosocial.cms.site import SiteConfig
from rhosocial.cms.views import DocumentTagsView

BLOCKS = BlockList(root=(ParagraphBlock(id="b1", content=(TextNode(text="Body."),)),))
NOW = datetime(2026, 12, 22, 9, 0, tzinfo=UTC)


class Corpus:
    """The tag and document services over one real repository set."""

    def __init__(self, repositories: Repositories) -> None:
        self.repositories = repositories
        self.clock = Clock()
        self.tags = TagService(self.tag_repository, self.document_repository, self.clock)
        self.documents = DocumentService(
            self.document_repository,
            repositories.collections,
            self.clock,
            self.tags,
        )

    @property
    def tag_repository(self) -> TagRepository:
        assert self.repositories.tags is not None
        return self.repositories.tags

    @property
    def document_repository(self) -> DocumentRepository:
        return self.repositories.documents

    async def create(
        self,
        *,
        tags: tuple[str, ...] = (),
        visibility: Visibility | None = None,
        title: str = "Notes",
        actor: str = "alice",
    ) -> Document:
        """Create one document through the service, then read it back."""
        request = DocumentCreateInput(
            slug=f"doc-{uuid4().hex[:8]}",
            title=title,
            tags=tags,
            visibility=visibility or Visibility(),
            blocks=BLOCKS,
        )
        created = await self.documents.create(request, actor=actor)
        detail = await self.document_repository.get(created.document.id)
        assert detail is not None
        return detail.document

    async def assign(
        self,
        document_id: UUID,
        names: tuple[str, ...],
        *,
        viewer: str = "alice",
        actor: str = "alice",
        expected_revision: int | None = None,
    ) -> DocumentTagsView:
        request = DocumentTagsInput(
            document_id=document_id,
            tags=names,
            expected_revision=expected_revision,
        )
        return await self.tags.assign(
            request,
            viewer=Viewer(subject=viewer),
            actor=actor,
        )

    async def memberships(self, document_id: UUID) -> tuple[UUID, ...]:
        rows = await DocumentTagModel.find_all(DocumentTagModel.c.document_id == document_id)
        return tuple(row.tag_id for row in rows)

    async def history_size(self, document_id: UUID) -> int:
        editor = await self.document_repository.editor(document_id)
        assert editor is not None
        return len(editor.history.versions)


@pytest.fixture()
async def repositories(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> AsyncIterator[Repositories]:
    """One fresh SQLite CMS schema per test, with every real repository."""
    environment = SqliteEnvironment(tmp_path / "tags.sqlite3")
    environment.adapt(monkeypatch)
    storage = await environment.prepare()
    try:
        yield Repositories(
            collections=ActiveRecordCollectionRepository(storage),
            collection_members=ActiveRecordCollectionMemberRepository(storage),
            documents=ActiveRecordDocumentRepository(storage),
            drafts=ActiveRecordDraftRepository(storage),
            publications=ActiveRecordPublicationRepository(storage),
            suggestions=ActiveRecordSuggestionRepository(storage),
            tags=ActiveRecordTagRepository(storage),
        )
    finally:
        await environment.release()


@pytest.fixture()
def corpus(repositories: Repositories) -> Corpus:
    return Corpus(repositories)


class TestTagRules:
    """The canonical form, the fold and the bound of a tag name."""

    @pytest.mark.parametrize(
        ("raw", "canonical"),
        [
            ("  Rust  ", "Rust"),
            ("#rust", "rust"),
            (" # rust ", "rust"),
            ("multiple   spaces", "multiple spaces"),
            ("ine\u0301", "iné"),
            ("指南", "指南"),
            ("cms & more", "cms & more"),
        ],
    )
    def test_normalization(self, raw: str, canonical: str) -> None:
        assert TagRules.normalize(raw) == canonical

    @pytest.mark.parametrize("raw", ["", "  ", "#", " # "])
    def test_empty_names_are_refused(self, raw: str) -> None:
        with pytest.raises(ValueError):
            TagRules.normalize(raw)

    @pytest.mark.parametrize("raw", ["x\x00tag", "x\ttag", "x\ntag", "x\x7ftag"])
    def test_control_characters_are_refused(self, raw: str) -> None:
        with pytest.raises(ValueError):
            TagRules.normalize(raw)

    def test_the_bound_is_fifty_characters(self) -> None:
        assert len(TagRules.validate("a" * 50)) == 50
        with pytest.raises(ValueError):
            TagRules.validate("a" * 51)

    @pytest.mark.parametrize(
        ("left", "right"),
        [
            ("Rust", "rust"),
            ("RUST", "rust"),
            ("Straße", "STRASSE"),
            ("cafe\u0301", "café"),
        ],
    )
    def test_the_fold_is_case_and_composition_insensitive(self, left: str, right: str) -> None:
        assert TagRules.normalize_key(left) == TagRules.normalize_key(right)

    def test_the_fold_keeps_distinct_words_apart(self) -> None:
        assert TagRules.normalize_key("Rust") != TagRules.normalize_key("rustic")


class TestTagValue:
    """The vocabulary entry itself."""

    def test_the_key_is_derived_when_it_is_omitted(self) -> None:
        tag = Tag(id=uuid4(), name="Rust", created_by="alice", created_at=NOW)
        assert tag.normalized_name == "rust"

    @pytest.mark.parametrize(
        "payload",
        [
            {"name": "  Rust "},
            {"name": "Rust", "normalized_name": "other"},
        ],
    )
    def test_a_non_canonical_name_or_disagreeing_key_is_refused(
        self, payload: dict[str, str]
    ) -> None:
        with pytest.raises(ValidationError):
            Tag(id=uuid4(), created_by="alice", created_at=NOW, **payload)

    def test_a_rename_changes_the_key_and_keeps_the_id(self) -> None:
        tag = Tag(id=uuid4(), name="Rust", created_by="alice", created_at=NOW)
        renamed = tag.renamed("Rust Lang", actor="bob", at=NOW)
        assert renamed.id == tag.id
        assert renamed.name == "Rust Lang"
        assert renamed.normalized_name == "rust lang"
        assert renamed.updated_by == "bob"

    def test_a_tombstone_names_the_survivor_and_refuses_itself(self) -> None:
        tag = Tag(id=uuid4(), name="Rust", created_by="alice", created_at=NOW)
        target = uuid4()
        merged = tag.merged_into(target, actor="alice", at=NOW)
        assert merged.merged_into_id == target
        assert merged.is_tombstone
        with pytest.raises(ValueError):
            merged.merged_into(uuid4(), actor="alice", at=NOW)
        with pytest.raises(ValueError):
            tag.merged_into(tag.id, actor="alice", at=NOW)


class TestDocumentTags:
    """A document holds a bounded, canonical, folded-unique tag tuple."""

    def _document(self, tags: tuple[str, ...]) -> Document:
        return Document(
            id=uuid4(),
            slug="notes",
            locale="en",
            translation_group=uuid4(),
            title="Notes",
            tags=tags,
            created_by="alice",
            updated_by="alice",
            created_at=NOW,
            updated_at=NOW,
        )

    def test_canonical_tags_are_accepted(self) -> None:
        assert self._document(("Rust", "cms & more")).tags == ("Rust", "cms & more")

    @pytest.mark.parametrize(
        "tags",
        [
            ("Rust", "rust"),
            ("Straße", "STRASSE"),
            ("  Rust",),
            ("",),
            ("a" * 51,),
        ],
    )
    def test_non_canonical_or_folded_duplicates_are_refused(self, tags: tuple[str, ...]) -> None:
        with pytest.raises(ValidationError):
            self._document(tags)

    def test_more_than_the_bound_is_refused(self) -> None:
        with pytest.raises(ValidationError):
            self._document(tuple(f"tag-{index}" for index in range(Document.MAX_TAGS + 1)))


class TestInputs:
    """The typed action inputs own their validation."""

    def test_document_tags_input_folds_the_names(self) -> None:
        request = DocumentTagsInput(document_id=uuid4(), tags=(" # Rust ", "  cms  "))
        assert request.tags == ("Rust", "cms")

    @pytest.mark.parametrize(
        "tags",
        [("Rust", "rust"), tuple(f"tag-{index}" for index in range(33))],
    )
    def test_the_input_refuses_duplicates_and_the_bound(self, tags: tuple[str, ...]) -> None:
        with pytest.raises(ValidationError):
            DocumentTagsInput(document_id=uuid4(), tags=tags)

    def test_the_input_forbids_an_extra_field(self) -> None:
        with pytest.raises(ValidationError):
            DocumentTagsInput(document_id=uuid4(), user_id="someone-else")


class TestAssignments:
    """Creating with tags, replacing them, and the mapping/mirror bond."""

    async def test_create_ensures_and_assigns_the_input_tags(self, corpus: Corpus) -> None:
        document = await corpus.create(tags=(" # Rust ", "cms   & more"))
        assert document.tags == ("cms & more", "Rust")
        memberships = await corpus.memberships(document.id)
        assert len(memberships) == 2
        tags = await corpus.tags.tags_for(document.id)
        assert [tag.name for tag in tags] == ["cms & more", "Rust"]

    async def test_assign_replaces_the_set_without_a_version(self, corpus: Corpus) -> None:
        document = await corpus.create(tags=("first", "second"))
        head = document.head_version_id
        revision = document.revision
        view = await corpus.assign(document.id, ("third", "first"))
        refreshed = await corpus.document_repository.get(document.id)
        assert refreshed is not None
        assert refreshed.document.tags == ("first", "third")
        assert refreshed.document.revision == revision
        assert refreshed.document.head_version_id == head
        assert await corpus.history_size(document.id) == 1
        assert refreshed.document.updated_by == "alice"
        assert [tag.name for tag in view.tags] == ["first", "third"]

    async def test_assignment_is_idempotent_per_pair(self, corpus: Corpus) -> None:
        document = await corpus.create(tags=("one", "two"))
        await corpus.assign(document.id, ("one", "two"))
        await corpus.assign(document.id, ("one", "two"))
        assert len(await corpus.memberships(document.id)) == 2

    async def test_assigning_an_empty_set_clears_the_mapping(self, corpus: Corpus) -> None:
        document = await corpus.create(tags=("one",))
        await corpus.assign(document.id, ())
        assert await corpus.memberships(document.id) == ()
        refreshed = await corpus.document_repository.get(document.id)
        assert refreshed is not None
        assert refreshed.document.tags == ()

    async def test_an_unknown_document_is_a_not_found(self, corpus: Corpus) -> None:
        with pytest.raises(DocumentNotFoundError):
            await corpus.assign(uuid4(), ("one",))

    async def test_a_stale_revision_is_a_conflict(self, corpus: Corpus) -> None:
        document = await corpus.create(tags=("one",))
        with pytest.raises(RevisionConflictError):
            await corpus.assign(document.id, ("two",), expected_revision=0)

    async def test_more_than_the_bound_is_a_tag_limit(self, corpus: Corpus) -> None:
        await corpus.create()
        with pytest.raises(TagLimitError):
            await corpus.tags.ensure(
                tuple(f"tag-{index}" for index in range(Document.MAX_TAGS + 1)),
                actor="alice",
            )

    async def test_the_mapping_is_authoritative_over_the_mirror(self, corpus: Corpus) -> None:
        document = await corpus.create(tags=("mapped",))
        row = await DocumentModel.find_one(document.id)
        assert row is not None
        row.tags = ["drift"]
        await row.save()
        refreshed = await corpus.document_repository.get(document.id)
        assert refreshed is not None
        assert refreshed.document.tags == ("mapped",)

    async def test_the_jsonb_list_is_the_fallback_without_a_mapping(self, corpus: Corpus) -> None:
        document = await corpus.create(tags=("mapped",))
        for row in await DocumentTagModel.find_all(DocumentTagModel.c.document_id == document.id):
            await row.delete()
        row = await DocumentModel.find_one(document.id)
        assert row is not None
        row.tags = ["legacy"]
        await row.save()
        refreshed = await corpus.document_repository.get(document.id)
        assert refreshed is not None
        assert refreshed.document.tags == ("legacy",)


class TestVocabularyWrites:
    """Rename, merge and cleanup keep the vocabulary honest."""

    async def test_a_rename_changes_the_display_everywhere(self, corpus: Corpus) -> None:
        document = await corpus.create(tags=("Rust",))
        tag = await corpus.tags.resolve_name("rust")
        assert tag is not None
        view = await corpus.tags.rename(
            TagRenameInput(tag_id=tag.id, name="Rust Lang"),
            actor="alice",
        )
        assert view.id == tag.id
        assert view.name == "Rust Lang"
        tags = await corpus.tags.tags_for(document.id)
        assert [item.name for item in tags] == ["Rust Lang"]
        row = await DocumentModel.find_one(document.id)
        assert row is not None
        assert row.tags == ["Rust Lang"]
        assert await corpus.tags.resolve_name("rust") is None
        assert await corpus.tags.resolve_name("rust lang") is not None

    async def test_a_rename_onto_an_existing_key_is_a_conflict(self, corpus: Corpus) -> None:
        document = await corpus.create(tags=("Rust", "Go"))
        rust = await corpus.tags.resolve_name("rust")
        other = await corpus.tags.resolve_name("go")
        assert rust is not None and other is not None
        with pytest.raises(TagNameConflictError):
            await corpus.tags.rename(
                TagRenameInput(tag_id=other.id, name="RUST"),
                actor="alice",
            )
        del document

    async def test_an_unknown_rename_is_a_not_found(self, corpus: Corpus) -> None:
        with pytest.raises(TagNotFoundError):
            await corpus.tags.rename(
                TagRenameInput(tag_id=uuid4(), name="Rust"),
                actor="alice",
            )

    async def test_merge_re_points_memberships_and_keeps_a_tombstone(self, corpus: Corpus) -> None:
        first = await corpus.create(tags=("Rust",), title="First")
        second = await corpus.create(tags=("rust-lang",), title="Second")
        source = await corpus.tags.resolve_name("rust-lang")
        target = await corpus.tags.resolve_name("rust")
        assert source is not None and target is not None
        merged = await corpus.tags.merge(
            TagMergeInput(source_tag_id=source.id, target_tag_id=target.id),
            actor="alice",
        )
        assert merged.name == "Rust"
        assert await corpus.tags.resolve_name("rust-lang") is not None
        assert [item.name for item in await corpus.tags.tags_for(second.id)] == ["Rust"]
        tombstones = await TagModel.find_all(TagModel.c.merged_into_id == target.id)
        assert [row.id for row in tombstones] == [source.id]
        assert [item.name for item in await corpus.tags.tags_for(first.id)] == ["Rust"]

    async def test_merge_deduplicates_an_overlapping_pair(self, corpus: Corpus) -> None:
        document = await corpus.create(tags=("Rust", "rust-lang"))
        source = await corpus.tags.resolve_name("rust-lang")
        target = await corpus.tags.resolve_name("rust")
        assert source is not None and target is not None
        await corpus.tags.merge(
            TagMergeInput(source_tag_id=source.id, target_tag_id=target.id),
            actor="alice",
        )
        assert await corpus.memberships(document.id) == (target.id,)
        assert [item.name for item in await corpus.tags.tags_for(document.id)] == ["Rust"]

    async def test_merge_guards_itself_and_a_tombstone(self, corpus: Corpus) -> None:
        await corpus.create(tags=("Rust", "rust-lang"))
        source = await corpus.tags.resolve_name("rust-lang")
        target = await corpus.tags.resolve_name("rust")
        assert source is not None and target is not None
        with pytest.raises(TagStateError):
            await corpus.tags.merge(
                TagMergeInput(source_tag_id=target.id, target_tag_id=target.id),
                actor="alice",
            )
        await corpus.tags.merge(
            TagMergeInput(source_tag_id=source.id, target_tag_id=target.id),
            actor="alice",
        )
        with pytest.raises(TagStateError):
            await corpus.tags.merge(
                TagMergeInput(source_tag_id=source.id, target_tag_id=target.id),
                actor="alice",
            )

    async def test_cleanup_drops_only_unreferenced_tags(self, corpus: Corpus) -> None:
        await corpus.create(tags=("used",))
        await corpus.tags.ensure(("unused",), actor="alice")
        assert await corpus.tags.cleanup(dry_run=True) == 1
        unused = await corpus.tags.resolve_name("unused")
        assert unused is not None
        assert await corpus.tags.cleanup() == 1
        assert await corpus.tags.resolve_name("unused") is None
        assert await corpus.tags.resolve_name("used") is not None


class TestViewerCounts:
    """Counts and pages only see the documents a viewer admits."""

    async def test_counts_are_viewer_admitted(self, corpus: Corpus) -> None:
        await corpus.create(tags=("shared",), title="Private")
        await corpus.create(
            tags=("shared",),
            title="Public",
            visibility=Visibility(audience="public"),
        )
        owner = await corpus.tags.list(
            TagListInput(limit=50, include_empty=True),
            viewer=Viewer(subject="alice"),
        )
        other = await corpus.tags.list(
            TagListInput(limit=50, include_empty=True),
            viewer=Viewer(subject="bob"),
        )
        anonymous = await corpus.tags.list(
            TagListInput(limit=50, include_empty=True),
            viewer=Viewer(subject="public-reader"),
        )
        assert [item.count for item in owner.items] == [2]
        assert [item.count for item in other.items] == [1]
        assert [item.count for item in anonymous.items] == [1]

    async def test_the_tag_page_is_viewer_filtered_and_paginated(self, corpus: Corpus) -> None:
        for index in range(3):
            await corpus.create(
                tags=("visible",),
                title=f"Public {index}",
                visibility=Visibility(audience="public"),
            )
        await corpus.create(tags=("visible",), title="Private")
        tag = await corpus.tags.resolve_name("visible")
        assert tag is not None
        first = await corpus.tags.page(tag.id, viewer=Viewer(subject="bob"), page=1, limit=2)
        assert first.total == 3
        assert len(first.documents) == 2
        assert first.has_next
        second = await corpus.tags.page(tag.id, viewer=Viewer(subject="bob"), page=2, limit=2)
        assert len(second.documents) == 1
        assert second.has_previous

    async def test_an_unknown_tag_page_is_a_not_found(self, corpus: Corpus) -> None:
        with pytest.raises(TagNotFoundError):
            await corpus.tags.page(uuid4(), viewer=Viewer(subject="bob"))


class TestDocumentTagsAction:
    """One ActionSpec generates the REST route, the MCP tool and the Web entry."""

    def _controller(self, corpus: Corpus) -> DocumentsController:
        return DocumentsController(
            corpus.documents,
            SiteConfig(base_url="http://testserver", title="Test CMS"),
            corpus.tags,
            SearchService(InMemorySearchRepository(), corpus.clock),
            SiteRouteService(InMemorySiteRouteRepository(), corpus.documents, corpus.clock),
        )

    def test_the_spec_declares_the_write_contract(self, corpus: Corpus) -> None:
        controller = self._controller(corpus)
        spec = next(spec for spec in controller.actions if spec.id == "document.tags")
        assert spec.input is DocumentTagsInput
        assert spec.output is DocumentTagsView
        assert spec.scopes == frozenset({"cms.documents:write"})
        assert spec.effect == "write"
        assert spec.surfaces == frozenset({"rest", "mcp"})
        assert spec.rest is not None
        assert spec.rest.method == "PUT"
        assert spec.rest.path == "/documents/{document_id}/tags"
        assert spec.mcp is not None
        assert spec.mcp.tool == "cms_documents_tags"

    async def test_the_action_replaces_the_set(self, corpus: Corpus) -> None:
        document = await corpus.create(tags=("old",))
        controller = self._controller(corpus)
        view = await controller.run(
            "document.tags",
            self._context(DocumentTagsInput(document_id=document.id, tags=("Fresh",))),
            surface=abare_surface(),
        )
        assert isinstance(view, DocumentTagsView)
        assert view.document.id == document.id
        assert view.document.tags == ("Fresh",)
        assert [tag.name for tag in view.tags] == ["Fresh"]

    async def test_the_action_refuses_a_stale_revision(self, corpus: Corpus) -> None:
        document = await corpus.create(tags=("old",))
        controller = self._controller(corpus)
        with pytest.raises(RevisionConflictError):
            await controller.run(
                "document.tags",
                self._context(
                    DocumentTagsInput(
                        document_id=document.id,
                        tags=("Fresh",),
                        expected_revision=0,
                    )
                ),
                surface=abare_surface(),
            )

    @staticmethod
    def _context(payload: object) -> ActionContext:
        return ActionContext(
            identity=FrameworkPrincipal(
                subject="alice",
                scopes=frozenset({"cms.documents:write"}),
            ),
            input=payload,
        )


class TestFeedCategories:
    """A tagged entry carries RSS and Atom categories."""

    @staticmethod
    def _entry(tags: tuple[str, ...]) -> FeedEntry:
        return FeedEntry(
            document_id=uuid4(),
            version_id=uuid4(),
            title="Hello",
            link=HttpUrl("https://example.test/articles/hello"),
            summary="A short summary.",
            author="Ada Lovelace",
            published=NOW,
            updated=NOW,
            blocks=BLOCKS,
            tags=tags,
        )

    def test_rss_items_carry_category_elements(self) -> None:
        channel = FeedChannel(
            title="Example",
            description="Articles",
            link=HttpUrl("https://example.test/"),
            feed_url=HttpUrl("https://example.test/feed"),
            entries=(self._entry(("Rust", "cms & more")),),
        )
        xml = FeedRenderer(format=FeedFormat.RSS, mode="full").render(channel)
        item = ET.fromstring(xml).find("channel/item")
        assert item is not None
        assert [node.text for node in item.findall("category")] == ["Rust", "cms & more"]

    def test_atom_entries_carry_category_terms(self) -> None:
        channel = FeedChannel(
            title="Example",
            description="Articles",
            link=HttpUrl("https://example.test/"),
            feed_url=HttpUrl("https://example.test/feed"),
            entries=(self._entry(("Rust", "指南")),),
        )
        xml = FeedRenderer(format=FeedFormat.ATOM, mode="full").render(channel)
        entry = ET.fromstring(xml).find("{http://www.w3.org/2005/Atom}entry")
        assert entry is not None
        terms = [
            node.attrib["term"] for node in entry.findall("{http://www.w3.org/2005/Atom}category")
        ]
        assert terms == ["Rust", "指南"]
