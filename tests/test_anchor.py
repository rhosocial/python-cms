# tests/test_anchor.py
"""Content anchors: name grammar, selectors, URI form, JSON form and statuses."""

import json
from uuid import UUID

import pytest
from pydantic import TypeAdapter, ValidationError
from support import Identifiers

from rhosocial.cms.domain import BlockId
from rhosocial.cms.domain.anchor import (
    AnchorName,
    AnchorResolution,
    AnchorSelector,
    AnchorSelectorKind,
    AnchorStatus,
    AnchorTarget,
    BlockName,
    ChannelName,
    ContentAnchor,
    NameRules,
    PinnedAnchor,
    PublicationState,
)
from rhosocial.cms.domain.blocks import BlockNameRules

DOCUMENT = Identifiers.DOCUMENT
OTHER_DOCUMENT = Identifiers.OTHER_DOCUMENT
COLLECTION = Identifiers.COLLECTION
VERSION_1 = Identifiers.VERSION_1
VERSION_2 = Identifiers.VERSION_2
COMPILATION = UUID("018f4a1e-0000-7000-8000-000000000701")
BLOCK = "b6d5b410d0db"

ANCHOR_NAME = TypeAdapter(AnchorName)
BLOCK_NAME = TypeAdapter(BlockName)
CHANNEL_NAME = TypeAdapter(ChannelName)
BLOCK_ID = TypeAdapter(BlockId)

SELECTORS: list[AnchorSelector] = [
    AnchorSelector.head(),
    AnchorSelector.published(),
    AnchorSelector.published("main"),
    AnchorSelector.version(VERSION_1),
    AnchorSelector.draft(),
]
SELECTOR_TOKENS: list[str] = [
    "head",
    "published",
    "published@main",
    f"version:{VERSION_1}",
    "draft",
]
SELECTOR_CASES = list(zip(SELECTORS, SELECTOR_TOKENS, strict=True))

DOCUMENT_ANCHORS: list[ContentAnchor] = [
    ContentAnchor(
        collection_id=collection_id,
        document_id=DOCUMENT,
        block_id=block_id,
        selector=selector,
    )
    for selector in SELECTORS
    for collection_id in (None, COLLECTION)
    for block_id in (None, BLOCK)
]
ANCHORS: list[ContentAnchor] = [
    ContentAnchor.for_collection(COLLECTION),
    ContentAnchor.for_compilation(COLLECTION, COMPILATION),
    *DOCUMENT_ANCHORS,
]


class TestNameGrammar:
    """Slugs and block names are path-safe and never reserved words."""

    @pytest.mark.parametrize(
        "name",
        ["a", "Arch-Overview", "café", "文档-1", "a_b-c9", "x" * 80],
    )
    def test_safe_names_are_accepted(self, name: str) -> None:
        assert ANCHOR_NAME.validate_python(name) == name

    def test_names_are_nfc_normalised(self) -> None:
        assert ANCHOR_NAME.validate_python("e\u0301") == "\u00e9"

    def test_authored_case_is_preserved(self) -> None:
        assert ANCHOR_NAME.validate_python("Arch-Overview") == "Arch-Overview"
        assert BLOCK_NAME.validate_python("Figure-A") == "Figure-A"

    @pytest.mark.parametrize(
        ("left", "right"),
        [
            ("Arch-Overview", "arch-overview"),
            ("Straße", "STRASSE"),
            ("e\u0301", "\u00e9"),
            ("HEAD", "head"),
        ],
    )
    def test_uniqueness_is_case_folded(self, left: str, right: str) -> None:
        assert left != right
        assert NameRules.uniqueness_key(left) == NameRules.uniqueness_key(right)

    def test_uniqueness_distinguishes_real_differences(self) -> None:
        assert NameRules.uniqueness_key("head-1") != NameRules.uniqueness_key("head-2")
        assert NameRules.uniqueness_key("\u00e9") != NameRules.uniqueness_key("e")

    @pytest.mark.parametrize(
        "name",
        [
            "",
            "a/b",
            "a#b",
            "a@b",
            "a?b",
            "a%b",
            "a&b",
            "a=b",
            "a+b",
            "a:b",
            "a;b",
            "a,b",
            "a.b",
            "a b",
            "a\tb",
            "a\nb",
            "a\u200bb",
        ],
    )
    def test_unsafe_characters_are_rejected(self, name: str) -> None:
        with pytest.raises(ValidationError):
            ANCHOR_NAME.validate_python(name)

    @pytest.mark.parametrize("numeric", ["123", "007", "١٢٣"])
    def test_pure_numeric_names_are_rejected(self, numeric: str) -> None:
        with pytest.raises(ValidationError):
            ANCHOR_NAME.validate_python(numeric)
        with pytest.raises(ValidationError):
            BLOCK_NAME.validate_python(numeric)

    @pytest.mark.parametrize("punctuation", ["-", "_", "--__"])
    def test_a_name_needs_a_letter_or_digit(self, punctuation: str) -> None:
        with pytest.raises(ValidationError):
            ANCHOR_NAME.validate_python(punctuation)
        with pytest.raises(ValidationError):
            BLOCK_NAME.validate_python(punctuation)

    @pytest.mark.parametrize(
        "reserved",
        ["head", "HEAD", "Head", "published", "Published", "draft", "DRAFT", "latest", "LaTeSt"],
    )
    def test_reserved_words_are_rejected_as_names(self, reserved: str) -> None:
        with pytest.raises(ValidationError):
            ANCHOR_NAME.validate_python(reserved)
        with pytest.raises(ValidationError):
            BLOCK_NAME.validate_python(reserved)

    @pytest.mark.parametrize("name", ["head-1", "published_2", "drafting", "latest-news"])
    def test_reserved_words_only_match_exactly(self, name: str) -> None:
        assert ANCHOR_NAME.validate_python(name) == name
        assert BLOCK_NAME.validate_python(name) == name

    def test_reserved_matching_is_case_insensitive(self) -> None:
        assert NameRules.is_reserved("HeAd")
        assert not NameRules.is_reserved("headline")
        assert NameRules.RESERVED == {"head", "published", "draft", "latest"}

    def test_anchor_name_length_boundary(self) -> None:
        assert len(ANCHOR_NAME.validate_python("x" * 80)) == 80
        with pytest.raises(ValidationError):
            ANCHOR_NAME.validate_python("x" * 81)

    def test_block_name_length_boundary(self) -> None:
        assert len(BLOCK_NAME.validate_python("x" * 80)) == 80
        with pytest.raises(ValidationError):
            BLOCK_NAME.validate_python("x" * 81)

    def test_anchor_and_block_names_share_one_rule(self) -> None:
        assert BlockNameRules is NameRules

    @pytest.mark.parametrize("block_id", ["b", "B6", "0", "a.b_c-9", "x" * 80])
    def test_block_ids_follow_the_wire_pattern(self, block_id: str) -> None:
        assert BLOCK_ID.validate_python(block_id) == block_id

    @pytest.mark.parametrize(
        "block_id",
        ["", ".leading", "-leading", "_leading", "a/b", "a:b", "a b", "a@b", "x" * 81],
    )
    def test_invalid_block_ids_are_rejected(self, block_id: str) -> None:
        with pytest.raises(ValidationError):
            BLOCK_ID.validate_python(block_id)

    @pytest.mark.parametrize("channel", ["main", "web", "a1", "a-b-c", "x" * 50])
    def test_channels_follow_the_publication_grammar(self, channel: str) -> None:
        assert CHANNEL_NAME.validate_python(channel) == channel

    @pytest.mark.parametrize(
        "channel",
        ["", "Main", "a_b", "a b", "-a", "a-", "a--b", "a@b", "x" * 51],
    )
    def test_invalid_channels_are_rejected(self, channel: str) -> None:
        with pytest.raises(ValidationError):
            CHANNEL_NAME.validate_python(channel)


class TestSelector:
    """One selector: a movable ref or an immutable version id."""

    def test_head_is_the_default(self) -> None:
        selector = AnchorSelector()
        assert selector.kind is AnchorSelectorKind.HEAD
        assert selector == AnchorSelector.head()
        assert selector.channel is None
        assert selector.version_id is None

    @pytest.mark.parametrize(("selector", "token"), SELECTOR_CASES)
    def test_token_round_trip(self, selector: AnchorSelector, token: str) -> None:
        assert selector.to_token() == token
        assert AnchorSelector.from_token(token) == selector

    @pytest.mark.parametrize(
        ("token", "expected"),
        [
            ("HEAD", AnchorSelector.head()),
            ("Published", AnchorSelector.published()),
            ("PUBLISHED@main", AnchorSelector.published("main")),
            (f"VERSION:{str(VERSION_1).upper()}", AnchorSelector.version(VERSION_1)),
            ("DrAfT", AnchorSelector.draft()),
        ],
    )
    def test_keywords_are_case_insensitive(self, token: str, expected: AnchorSelector) -> None:
        assert AnchorSelector.from_token(token) == expected

    @pytest.mark.parametrize(
        "kwargs",
        [
            {"kind": "head", "channel": "main"},
            {"kind": "head", "version_id": VERSION_1},
            {"kind": "published", "version_id": VERSION_1},
            {"kind": "version"},
            {"kind": "version", "channel": "main", "version_id": VERSION_1},
            {"kind": "draft", "channel": "main"},
            {"kind": "draft", "version_id": VERSION_1},
        ],
    )
    def test_inconsistent_selectors_are_rejected(self, kwargs: dict[str, object]) -> None:
        with pytest.raises(ValidationError):
            AnchorSelector.model_validate(kwargs)

    @pytest.mark.parametrize(
        "token",
        [
            "",
            "latest",
            "head@main",
            "published@",
            "published@Main",
            "published@main@x",
            "version",
            "version:",
            "version:not-a-uuid",
            f"version:{{{VERSION_1}}}",
            f"version:{str(VERSION_1).replace('-', '')}",
            " head",
            "head ",
        ],
    )
    def test_invalid_tokens_are_rejected(self, token: str) -> None:
        with pytest.raises(ValueError):
            AnchorSelector.from_token(token)

    def test_movability_and_editor_scope(self) -> None:
        assert AnchorSelector.head().is_movable
        assert AnchorSelector.published("main").is_movable
        assert AnchorSelector.draft().is_movable
        assert not AnchorSelector.version(VERSION_1).is_movable
        assert AnchorSelector.draft().is_editor_only
        assert not AnchorSelector.head().is_editor_only
        assert not AnchorSelector.published().is_editor_only
        assert not AnchorSelector.version(VERSION_1).is_editor_only

    def test_selector_is_frozen(self) -> None:
        selector = AnchorSelector.head()
        with pytest.raises(ValidationError):
            selector.kind = AnchorSelectorKind.DRAFT


class TestContentAnchor:
    """The canonical URI covers collection, document, selector and block."""

    def test_selector_defaults_to_head(self) -> None:
        anchor = ContentAnchor(document_id=DOCUMENT)
        assert anchor.selector == AnchorSelector.head()
        assert anchor.to_uri() == f"cms://document/{DOCUMENT}/versions/head"

    def test_document_form(self) -> None:
        anchor = ContentAnchor.for_document(DOCUMENT)
        assert str(anchor) == f"cms://document/{DOCUMENT}/versions/head"
        assert not anchor.is_collection_qualified

    def test_block_form(self) -> None:
        anchor = ContentAnchor.for_block(
            DOCUMENT,
            BLOCK,
            selector=AnchorSelector.version(VERSION_1),
        )
        assert (
            anchor.to_uri()
            == f"cms://document/{DOCUMENT}/versions/version:{VERSION_1}/blocks/{BLOCK}"
        )

    def test_collection_form(self) -> None:
        anchor = ContentAnchor.for_document(DOCUMENT, collection_id=COLLECTION)
        assert (
            anchor.to_uri() == f"cms://collection/{COLLECTION}/documents/{DOCUMENT}/versions/head"
        )
        assert anchor.is_collection_qualified
        assert ContentAnchor.from_uri(anchor.to_uri()).collection_id == COLLECTION

    def test_collection_only_form(self) -> None:
        anchor = ContentAnchor.for_collection(COLLECTION)
        assert anchor.target is AnchorTarget.COLLECTION
        assert anchor.document_id is None
        assert anchor.compilation_id is None
        assert anchor.block_id is None
        assert anchor.to_uri() == f"cms://collection/{COLLECTION}"
        assert ContentAnchor.from_uri(anchor.to_uri()) == anchor

    def test_compilation_form(self) -> None:
        anchor = ContentAnchor.for_compilation(COLLECTION, COMPILATION)
        assert anchor.target is AnchorTarget.COMPILATION
        assert anchor.document_id is None
        assert anchor.to_uri() == f"cms://collection/{COLLECTION}/compilations/{COMPILATION}"
        assert ContentAnchor.from_uri(anchor.to_uri()) == anchor

    def test_document_target(self) -> None:
        assert ContentAnchor(document_id=DOCUMENT).target is AnchorTarget.DOCUMENT
        assert (
            ContentAnchor(document_id=DOCUMENT, collection_id=COLLECTION).target
            is AnchorTarget.DOCUMENT
        )

    @pytest.mark.parametrize(
        "kwargs",
        [
            {},
            {"collection_id": COLLECTION, "block_id": BLOCK},
            {"collection_id": COLLECTION, "selector": AnchorSelector.version(VERSION_1)},
            {"compilation_id": COMPILATION},
            {"collection_id": COLLECTION, "compilation_id": COMPILATION, "document_id": DOCUMENT},
            {"collection_id": COLLECTION, "compilation_id": COMPILATION, "block_id": BLOCK},
            {
                "collection_id": COLLECTION,
                "compilation_id": COMPILATION,
                "selector": AnchorSelector.published("main"),
            },
        ],
    )
    def test_inconsistent_targets_are_rejected(self, kwargs: dict[str, object]) -> None:
        with pytest.raises(ValidationError):
            ContentAnchor.model_validate(kwargs)

    @pytest.mark.parametrize("selector", SELECTORS)
    @pytest.mark.parametrize("collection_id", [None, COLLECTION])
    @pytest.mark.parametrize("block_id", [None, BLOCK])
    def test_uri_round_trip(
        self,
        selector: AnchorSelector,
        collection_id: UUID | None,
        block_id: str | None,
    ) -> None:
        anchor = ContentAnchor(
            collection_id=collection_id,
            document_id=DOCUMENT,
            block_id=block_id,
            selector=selector,
        )
        assert ContentAnchor.from_uri(anchor.to_uri()) == anchor

    def test_version_selector_keeps_its_colon(self) -> None:
        anchor = ContentAnchor(document_id=DOCUMENT, selector=AnchorSelector.version(VERSION_1))
        uri = anchor.to_uri()
        assert f"/versions/version:{VERSION_1}" in uri
        assert ContentAnchor.from_uri(uri).selector.version_id == VERSION_1
        published = ContentAnchor(
            document_id=DOCUMENT,
            selector=AnchorSelector.published("main"),
        )
        assert ContentAnchor.from_uri(published.to_uri()).selector.channel == "main"

    def test_canonical_forms_are_url_safe(self) -> None:
        structural = set("/:@")
        for anchor in ANCHORS:
            uri = anchor.to_uri()
            assert uri.isascii()
            assert "%" not in uri
            assert not any(character.isspace() for character in uri)
            assert all(
                character.isalnum() or character in "-._~" or character in structural
                for character in uri
            )

    def test_uuid_case_is_folded_but_the_shape_is_not_guessed(self) -> None:
        uri = f"cms://document/{str(DOCUMENT).upper()}/versions/HEAD"
        parsed = ContentAnchor.from_uri(uri)
        assert parsed.document_id == DOCUMENT
        assert parsed.selector == AnchorSelector.head()
        assert parsed.to_uri() == f"cms://document/{DOCUMENT}/versions/head"

    def test_collection_and_compilation_uuid_case_is_folded(self) -> None:
        uri = (
            f"cms://collection/{str(COLLECTION).upper()}"
            f"/compilations/{str(COMPILATION).upper()}"
        )
        assert ContentAnchor.from_uri(uri) == ContentAnchor.for_compilation(COLLECTION, COMPILATION)

    @pytest.mark.parametrize(
        "uri",
        [
            "",
            "cms://",
            f"CMS://document/{DOCUMENT}/versions/head",
            f"cms://document/{DOCUMENT}",
            f"cms://document/{DOCUMENT}/versions",
            f"cms://document/{DOCUMENT}/versions/head/",
            f"cms://document/{DOCUMENT}/versions/head/blocks",
            f"cms://document/{DOCUMENT}/versions/head/blocks/",
            f"cms://document/{DOCUMENT}/versions/head/extra/x",
            f"cms://document/{DOCUMENT}/Versions/head",
            f"cms://Document/{DOCUMENT}/versions/head",
            f"cms://document/{DOCUMENT}/versions/head?x=1",
            f"cms://document/{DOCUMENT}/versions/head#frag",
            f"cms://document/{{{DOCUMENT}}}/versions/head",
            f"cms://document/{str(DOCUMENT).replace('-', '')}/versions/head",
            "cms://document//versions/head",
            f"cms://document/{DOCUMENT}/versions/",
            f"cms://document/{DOCUMENT}/versions/head%20",
            f"cms://document/{DOCUMENT}/versions/head/blocks/a%2Fb",
            f"cms://document/{DOCUMENT}/versions/version:not-a-uuid",
            f"cms://collection/{COLLECTION}/{DOCUMENT}/versions/head",
            f"cms://collection/{COLLECTION}/documents/{DOCUMENT}/versions/head/blocks",
            f"cms://collection/{COLLECTION}/documents/{DOCUMENT}",
            f"cms://collection/not-a-uuid/documents/{DOCUMENT}/versions/head",
            f"cms://block/{DOCUMENT}/versions/head",
            "cms://collection",
            f"cms://collection/{COLLECTION}/",
            f"cms://collection/{COLLECTION}/compilations",
            f"cms://collection/{COLLECTION}/compilations/",
            f"cms://collection/{COLLECTION}/compilations/{COMPILATION}/blocks/{BLOCK}",
            f"cms://collection/{COLLECTION}/compilations/not-a-uuid",
            "cms://collection/not-a-uuid",
            f"cms://collection/{COLLECTION}/versions/head",
            f"cms://document/{DOCUMENT}/versions/head/compilations/{COMPILATION}",
        ],
    )
    def test_invalid_uris_are_rejected(self, uri: str) -> None:
        with pytest.raises(ValueError):
            ContentAnchor.from_uri(uri)

    def test_anchor_is_frozen_and_hashable(self) -> None:
        anchor = ContentAnchor(document_id=DOCUMENT)
        with pytest.raises(ValidationError):
            anchor.document_id = OTHER_DOCUMENT
        assert {anchor: "value"}[ContentAnchor(document_id=DOCUMENT)] == "value"

    def test_draft_is_editor_only(self) -> None:
        draft = ContentAnchor(document_id=DOCUMENT, selector=AnchorSelector.draft())
        assert draft.is_editor_only
        assert not ContentAnchor(document_id=DOCUMENT).is_editor_only


class TestStructuredJson:
    """The MCP-style structured field is the model dump, and it round-trips."""

    def test_dict_shape(self) -> None:
        anchor = ContentAnchor(
            collection_id=COLLECTION,
            document_id=DOCUMENT,
            block_id=BLOCK,
            selector=AnchorSelector.published("main"),
        )
        assert anchor.to_dict() == {
            "collection_id": str(COLLECTION),
            "compilation_id": None,
            "document_id": str(DOCUMENT),
            "block_id": BLOCK,
            "selector": {"kind": "published", "channel": "main", "version_id": None},
        }

    def test_collection_dict_shape(self) -> None:
        assert ContentAnchor.for_collection(COLLECTION).to_dict() == {
            "collection_id": str(COLLECTION),
            "compilation_id": None,
            "document_id": None,
            "block_id": None,
            "selector": {"kind": "head", "channel": None, "version_id": None},
        }

    @pytest.mark.parametrize("anchor", ANCHORS)
    def test_dict_round_trip(self, anchor: ContentAnchor) -> None:
        assert ContentAnchor.from_dict(anchor.to_dict()) == anchor

    def test_dict_is_json_serializable(self) -> None:
        anchor = ContentAnchor(document_id=DOCUMENT, selector=AnchorSelector.version(VERSION_1))
        assert json.loads(json.dumps(anchor.to_dict())) == anchor.to_dict()

    def test_omitted_selector_defaults_to_head(self) -> None:
        anchor = ContentAnchor.from_dict({"document_id": str(DOCUMENT)})
        assert anchor.selector == AnchorSelector.head()
        assert anchor.collection_id is None
        assert anchor.block_id is None

    def test_unknown_fields_are_rejected(self) -> None:
        with pytest.raises(ValidationError):
            ContentAnchor.from_dict({"document_id": str(DOCUMENT), "slug": "x"})

    def test_missing_document_is_rejected(self) -> None:
        with pytest.raises(ValidationError):
            ContentAnchor.from_dict({"selector": {"kind": "head"}})


class TestPinnedAnchor:
    """A persisted anchor stores the reference *and* the version it resolved to."""

    def test_head_moves_but_the_pin_does_not(self) -> None:
        anchor = ContentAnchor(document_id=DOCUMENT)
        first = PinnedAnchor.pin(anchor, VERSION_1)
        second = PinnedAnchor.pin(anchor, VERSION_2)
        assert first.is_movable
        assert first.resolved_version_id == VERSION_1
        assert second.resolved_version_id == VERSION_2
        assert first.resolved_version_id == VERSION_1

    def test_a_version_selector_pins_to_itself(self) -> None:
        anchor = ContentAnchor(document_id=DOCUMENT, selector=AnchorSelector.version(VERSION_1))
        pinned = PinnedAnchor.pin(anchor, VERSION_1)
        assert not pinned.is_movable
        assert pinned.resolved_version_id == VERSION_1
        with pytest.raises(ValidationError):
            PinnedAnchor.pin(anchor, VERSION_2)

    def test_dict_round_trip(self) -> None:
        pinned = PinnedAnchor.pin(ContentAnchor.for_block(DOCUMENT, BLOCK), VERSION_2)
        assert PinnedAnchor.from_dict(pinned.to_dict()) == pinned
        assert pinned.to_dict()["resolved_version_id"] == str(VERSION_2)

    @pytest.mark.parametrize(
        "anchor",
        [
            ContentAnchor.for_collection(COLLECTION),
            ContentAnchor.for_compilation(COLLECTION, COMPILATION),
        ],
    )
    def test_only_document_anchors_are_pinnable(self, anchor: ContentAnchor) -> None:
        with pytest.raises(ValidationError):
            PinnedAnchor.pin(anchor, VERSION_1)


class TestAnchorResolution:
    """Each answer carries exactly the fields it can honestly carry."""

    def test_exists_carries_the_whole_answer(self) -> None:
        resolution = AnchorResolution.exists(
            resolved_version_id=VERSION_1,
            is_head=True,
            publication=PublicationState.PUBLISHED,
            block_present=True,
        )
        assert resolution.status is AnchorStatus.EXISTS
        assert resolution.resolved_version_id == VERSION_1
        assert resolution.is_head is True
        assert resolution.publication is PublicationState.PUBLISHED
        assert resolution.block_present is True

    @pytest.mark.parametrize("missing", ["resolved_version_id", "is_head", "publication"])
    def test_exists_requires_the_three_facts(self, missing: str) -> None:
        data: dict[str, object] = {
            "status": "exists",
            "resolved_version_id": VERSION_1,
            "is_head": True,
            "publication": PublicationState.PUBLISHED,
        }
        del data[missing]
        with pytest.raises(ValidationError):
            AnchorResolution.model_validate(data)

    def test_block_absent_from_a_version_is_not_an_unknown_document(self) -> None:
        absent = AnchorResolution.exists(
            resolved_version_id=VERSION_1,
            is_head=True,
            publication=PublicationState.UNPUBLISHED,
            block_present=False,
        )
        assert absent.status is AnchorStatus.EXISTS
        assert absent.block_present is False
        assert AnchorResolution.unknown().status is AnchorStatus.UNKNOWN

    def test_exists_without_a_block_leaves_block_present_unset(self) -> None:
        resolution = AnchorResolution.exists(
            resolved_version_id=VERSION_1,
            is_head=False,
            publication=PublicationState.UNPUBLISHED,
        )
        assert resolution.block_present is None

    def test_unpublished_is_not_unknown(self) -> None:
        resolution = AnchorResolution.unpublished()
        assert resolution.status is AnchorStatus.UNPUBLISHED
        assert resolution.publication is PublicationState.UNPUBLISHED
        assert resolution.resolved_version_id is None
        assert AnchorResolution.unknown().status is AnchorStatus.UNKNOWN

    def test_empty_is_not_unknown_or_exists(self) -> None:
        empty = AnchorResolution.empty()
        assert empty.status is AnchorStatus.EMPTY
        assert empty != AnchorResolution.unknown()
        assert empty != AnchorResolution.exists(
            resolved_version_id=VERSION_1,
            is_head=True,
            publication=PublicationState.PUBLISHED,
        )
        assert empty.resolved_version_id is None
        assert empty.is_head is None
        assert empty.publication is PublicationState.UNPUBLISHED
        assert empty.block_present is False

    def test_deleted_and_unknown_are_distinct_and_carry_no_version(self) -> None:
        deleted = AnchorResolution.deleted()
        unknown = AnchorResolution.unknown()
        assert deleted.status is AnchorStatus.DELETED
        assert unknown.status is AnchorStatus.UNKNOWN
        assert deleted != unknown
        for resolution in (deleted, unknown):
            assert resolution.resolved_version_id is None
            assert resolution.is_head is None
            assert resolution.publication is None
            assert resolution.block_present is None

    @pytest.mark.parametrize(
        "data",
        [
            {"status": "deleted", "resolved_version_id": VERSION_1},
            {"status": "unknown", "block_present": False},
            {"status": "unpublished"},
            {
                "status": "unpublished",
                "resolved_version_id": VERSION_1,
                "publication": "unpublished",
            },
            {"status": "exists", "resolved_version_id": VERSION_1, "is_head": True},
            {"status": "empty"},
            {"status": "empty", "publication": "unpublished", "block_present": True},
            {"status": "empty", "publication": "published", "block_present": False},
            {
                "status": "empty",
                "publication": "unpublished",
                "block_present": False,
                "resolved_version_id": VERSION_1,
            },
        ],
    )
    def test_inconsistent_answers_are_rejected(self, data: dict[str, object]) -> None:
        with pytest.raises(ValidationError):
            AnchorResolution.model_validate(data)

    @pytest.mark.parametrize(
        "resolution",
        [
            AnchorResolution.exists(
                resolved_version_id=VERSION_1,
                is_head=True,
                publication=PublicationState.PUBLISHED,
                block_present=True,
            ),
            AnchorResolution.exists(
                resolved_version_id=VERSION_2,
                is_head=False,
                publication=PublicationState.UNPUBLISHED,
                block_present=False,
            ),
            AnchorResolution.deleted(),
            AnchorResolution.empty(),
            AnchorResolution.unpublished(),
            AnchorResolution.unknown(),
        ],
    )
    def test_dict_round_trip(self, resolution: AnchorResolution) -> None:
        assert AnchorResolution.from_dict(resolution.to_dict()) == resolution
        assert json.loads(json.dumps(resolution.to_dict())) == resolution.to_dict()

    def test_status_vocabulary(self) -> None:
        assert {status.value for status in AnchorStatus} == {
            "exists",
            "empty",
            "deleted",
            "unpublished",
            "unknown",
        }
        assert {state.value for state in PublicationState} == {"published", "unpublished"}

    @pytest.mark.parametrize("selector", SELECTORS)
    def test_a_deleted_document_answers_deleted_for_every_selector(
        self, selector: AnchorSelector
    ) -> None:
        anchor = ContentAnchor(document_id=DOCUMENT, selector=selector)
        resolution = AnchorResolution.deleted()
        assert ContentAnchor.from_uri(anchor.to_uri()) == anchor
        assert resolution.status is AnchorStatus.DELETED
        assert resolution.resolved_version_id is None

    @pytest.mark.parametrize("selector", SELECTORS)
    def test_an_empty_document_never_collapses_into_unknown(self, selector: AnchorSelector) -> None:
        anchor = ContentAnchor(document_id=DOCUMENT, selector=selector)
        resolution = AnchorResolution.empty()
        assert ContentAnchor.from_uri(anchor.to_uri()) == anchor
        assert resolution.status is AnchorStatus.EMPTY
        assert resolution.block_present is False
