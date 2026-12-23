# tests/test_render_request.py
"""Render request value objects: enums, scope rules, profiles, options and keys."""

import inspect
from collections.abc import Callable
from uuid import UUID

import pytest
from pydantic import BaseModel, HttpUrl, ValidationError

from rhosocial.cms.domain import Locale, rendering
from rhosocial.cms.domain.rendering import (
    MediaMode,
    MediaRequirement,
    NumberingScope,
    RenderCapability,
    RenderedFragment,
    RenderFormat,
    RenderModality,
    RenderOptions,
    RenderProfile,
    RenderRequest,
    RenderScope,
    RenderScopeKind,
)

COLLECTION = UUID("018f4a1e-0000-7000-8000-000000000101")
COMPILATION = UUID("018f4a1e-0000-7000-8000-000000000102")
VERSION = UUID("018f4a1e-0000-7000-8000-000000000103")
OTHER_VERSION = UUID("018f4a1e-0000-7000-8000-000000000104")
MEDIA = UUID("018f4a1e-0000-7000-8000-000000000105")
MEDIA_URL = "https://media.example.test/images/architecture.png"

MEDIA_REQUIREMENT = MediaRequirement(
    media_id=MEDIA,
    url=HttpUrl(MEDIA_URL),
    content_type="image/png",
    alt="Architecture overview",
)

INVALID_SCOPE_BUILDERS: list[Callable[[], RenderScope]] = [
    lambda: RenderScope(kind=RenderScopeKind.DOCUMENT, section="intro"),
    lambda: RenderScope(kind=RenderScopeKind.DOCUMENT, block_names=("intro",)),
    lambda: RenderScope(kind=RenderScopeKind.DOCUMENT, collection_id=COLLECTION),
    lambda: RenderScope(kind=RenderScopeKind.SECTION),
    lambda: RenderScope(kind=RenderScopeKind.SECTION, section="intro", block_ids=("b1",)),
    lambda: RenderScope(kind=RenderScopeKind.SECTION, section="intro", compilation_id=COMPILATION),
    lambda: RenderScope(kind=RenderScopeKind.BLOCKS),
    lambda: RenderScope(kind=RenderScopeKind.BLOCKS, block_names=("intro",), block_ids=("b1",)),
    lambda: RenderScope(kind=RenderScopeKind.BLOCKS, block_names=("intro",), section="intro"),
    lambda: RenderScope(kind=RenderScopeKind.BLOCKS, block_ids=("b1",), collection_id=COLLECTION),
    lambda: RenderScope(kind=RenderScopeKind.COLLECTION_COMPILATION),
    lambda: RenderScope(kind=RenderScopeKind.COLLECTION_COMPILATION, collection_id=COLLECTION),
    lambda: RenderScope(kind=RenderScopeKind.COLLECTION_COMPILATION, compilation_id=COMPILATION),
    lambda: RenderScope(
        kind=RenderScopeKind.COLLECTION_COMPILATION,
        collection_id=COLLECTION,
        compilation_id=COMPILATION,
        section="intro",
    ),
]

CACHE_VARIANTS: list[RenderRequest] = [
    RenderRequest(format=RenderFormat.HTML),
    RenderRequest(scope=RenderScope.for_section("intro")),
    RenderRequest(scope=RenderScope.for_blocks(names=("intro",))),
    RenderRequest(scope=RenderScope.for_blocks(ids=("b1",))),
    RenderRequest(scope=RenderScope.for_collection(COLLECTION, COMPILATION)),
    RenderRequest(profile=RenderProfile.html()),
    RenderRequest(
        profile=RenderProfile(capability=RenderCapability(modalities=(RenderModality.TEXT,)))
    ),
    RenderRequest(profile=RenderProfile(max_inline_bytes=1024)),
    RenderRequest(options=RenderOptions(numbering=NumberingScope.LOCAL)),
    RenderRequest(options=RenderOptions(media=MediaMode.OMIT)),
    RenderRequest(options=RenderOptions(language=Locale("fr"))),
    RenderRequest(options=RenderOptions(toc_depth=3)),
]

ROUND_TRIP_VALUES: list[BaseModel] = [
    RenderScope.document(),
    RenderScope.for_section("intro"),
    RenderScope.for_blocks(names=("intro", "details")),
    RenderScope.for_blocks(ids=("b1", "b2")),
    RenderScope.for_collection(COLLECTION, COMPILATION),
    RenderCapability(modalities=(RenderModality.MATH, RenderModality.TEXT)),
    RenderProfile.html(),
    RenderOptions(language=Locale("ar"), toc_depth=2, media=MediaMode.OMIT),
    RenderRequest(
        format=RenderFormat.HTML,
        scope=RenderScope.for_section("intro"),
        profile=RenderProfile.html(),
        options=RenderOptions(media=MediaMode.INLINE, language=Locale("zh-CN"), toc_depth=3),
    ),
    MEDIA_REQUIREMENT,
    RenderedFragment(
        body="<p>hello</p>",
        media=(MEDIA_REQUIREMENT,),
        warnings=("Mermaid rendered as code",),
        plain_text="hello",
    ),
]


class TestEnums:
    """Every enum is a closed, string-valued vocabulary."""

    def test_render_format_values(self) -> None:
        assert [value.value for value in RenderFormat] == [
            "html",
            "feed",
            "markdown",
            "text",
            "blocks",
            "jsonld",
        ]
        assert RenderFormat("jsonld") is RenderFormat.JSONLD
        assert isinstance(RenderFormat.HTML, str)

    def test_render_modality_values(self) -> None:
        assert [value.value for value in RenderModality] == [
            "text",
            "rich_text",
            "image",
            "math",
            "diagram",
            "embed",
            "interactive",
        ]

    def test_render_scope_kind_values(self) -> None:
        assert [value.value for value in RenderScopeKind] == [
            "document",
            "section",
            "blocks",
            "collection_compilation",
        ]

    def test_numbering_scope_values(self) -> None:
        assert [value.value for value in NumberingScope] == ["local", "document", "collection"]

    def test_media_mode_values(self) -> None:
        assert [value.value for value in MediaMode] == ["inline", "linked", "omit"]


class TestRenderScope:
    """One kind, exactly its own target fields, bounded selections."""

    def test_document_scope(self) -> None:
        scope = RenderScope.document()
        assert scope.kind is RenderScopeKind.DOCUMENT
        assert scope.section is None
        assert scope.block_names == ()
        assert scope.block_ids == ()
        assert scope.collection_id is None
        assert scope.compilation_id is None

    def test_section_scope(self) -> None:
        scope = RenderScope.for_section("intro")
        assert scope.kind is RenderScopeKind.SECTION
        assert scope.section == "intro"

    def test_block_scope_by_name(self) -> None:
        scope = RenderScope.for_blocks(names=("intro", "details"))
        assert scope.kind is RenderScopeKind.BLOCKS
        assert scope.block_names == ("intro", "details")
        assert scope.block_ids == ()

    def test_block_scope_by_id(self) -> None:
        scope = RenderScope.for_blocks(ids=("b1", "b2"))
        assert scope.block_ids == ("b1", "b2")
        assert scope.block_names == ()

    def test_collection_scope(self) -> None:
        scope = RenderScope.for_collection(COLLECTION, COMPILATION)
        assert scope.kind is RenderScopeKind.COLLECTION_COMPILATION
        assert scope.collection_id == COLLECTION
        assert scope.compilation_id == COMPILATION

    @pytest.mark.parametrize("build", INVALID_SCOPE_BUILDERS)
    def test_invalid_kind_combinations(self, build: Callable[[], RenderScope]) -> None:
        with pytest.raises(ValidationError):
            build()

    def test_block_selection_is_bounded(self) -> None:
        names = tuple(f"block-{index}" for index in range(RenderScope.MAX_BLOCK_REFS))
        assert len(RenderScope.for_blocks(names=names).block_names) == len(names)
        with pytest.raises(ValidationError):
            RenderScope.for_blocks(names=(*names, "one-too-many"))
        with pytest.raises(ValidationError):
            RenderScope.for_blocks(ids=tuple(f"b{index}" for index in range(101)))

    def test_block_names_reuse_the_shared_name_rule(self) -> None:
        with pytest.raises(ValidationError):
            RenderScope.for_blocks(names=("x" * 81,))
        with pytest.raises(ValidationError):
            RenderScope.for_blocks(names=("not a name",))
        with pytest.raises(ValidationError):
            RenderScope.for_blocks(names=("head",))

    def test_block_selections_are_unique(self) -> None:
        with pytest.raises(ValidationError):
            RenderScope.for_blocks(names=("intro", "Intro"))
        with pytest.raises(ValidationError):
            RenderScope.for_blocks(ids=("b1", "b1"))

    def test_section_name_is_bounded(self) -> None:
        with pytest.raises(ValidationError):
            RenderScope.for_section("x" * 81)


class TestRenderProfile:
    """Capability sets are canonical and the named profiles are coherent."""

    def test_capability_canonicalizes_order(self) -> None:
        capability = RenderCapability(modalities=(RenderModality.IMAGE, RenderModality.TEXT))
        assert capability.modalities == (RenderModality.TEXT, RenderModality.IMAGE)
        assert capability == RenderCapability(
            modalities=(RenderModality.TEXT, RenderModality.IMAGE)
        )

    def test_capability_rejects_duplicates(self) -> None:
        with pytest.raises(ValidationError):
            RenderCapability(modalities=(RenderModality.TEXT, RenderModality.TEXT))

    def test_supports(self) -> None:
        assert RenderProfile.html().supports(RenderModality.INTERACTIVE)
        assert not RenderProfile.text().supports(RenderModality.IMAGE)
        assert not RenderCapability().supports(RenderModality.TEXT)

    @pytest.mark.parametrize(
        ("build", "expected"),
        [
            (RenderProfile.html, set(RenderModality)),
            (
                RenderProfile.feed,
                {
                    RenderModality.TEXT,
                    RenderModality.RICH_TEXT,
                    RenderModality.IMAGE,
                    RenderModality.MATH,
                    RenderModality.EMBED,
                },
            ),
            (
                RenderProfile.markdown,
                {
                    RenderModality.TEXT,
                    RenderModality.RICH_TEXT,
                    RenderModality.IMAGE,
                    RenderModality.MATH,
                    RenderModality.DIAGRAM,
                    RenderModality.EMBED,
                },
            ),
            (RenderProfile.text, {RenderModality.TEXT}),
            (
                RenderProfile.blocks,
                {
                    RenderModality.TEXT,
                    RenderModality.RICH_TEXT,
                    RenderModality.IMAGE,
                    RenderModality.MATH,
                    RenderModality.DIAGRAM,
                    RenderModality.EMBED,
                },
            ),
        ],
    )
    def test_named_profile_modalities(
        self, build: Callable[[], RenderProfile], expected: set[RenderModality]
    ) -> None:
        assert set(build().modalities()) == expected

    def test_named_profile_budgets(self) -> None:
        for build in (RenderProfile.html, RenderProfile.feed):
            profile = build()
            assert profile.allows_inline_media
            assert profile.max_inline_bytes > 0
        for build in (RenderProfile.markdown, RenderProfile.text, RenderProfile.blocks):
            profile = build()
            assert not profile.allows_inline_media
            assert profile.max_inline_bytes == 0

    def test_defaults(self) -> None:
        profile = RenderProfile()
        assert profile.modalities() == ()
        assert profile.max_inline_bytes == 0
        assert not profile.allows_inline_media

    def test_inline_media_needs_a_budget(self) -> None:
        with pytest.raises(ValidationError):
            RenderProfile(allows_inline_media=True, max_inline_bytes=0)

    def test_inline_budget_is_bounded(self) -> None:
        with pytest.raises(ValidationError):
            RenderProfile(max_inline_bytes=RenderProfile.MAX_INLINE_BYTES + 1)
        with pytest.raises(ValidationError):
            RenderProfile(max_inline_bytes=-1)


class TestRenderOptions:
    """Options are declarative; only the pair with a profile is validated."""

    def test_defaults(self) -> None:
        options = RenderOptions()
        assert options.numbering is NumberingScope.DOCUMENT
        assert options.media is MediaMode.LINKED
        assert options.language is None
        assert options.toc_depth == 0

    def test_toc_depth_is_bounded(self) -> None:
        assert RenderOptions(toc_depth=RenderOptions.MAX_TOC_DEPTH).toc_depth == 6
        with pytest.raises(ValidationError):
            RenderOptions(toc_depth=7)
        with pytest.raises(ValidationError):
            RenderOptions(toc_depth=-1)

    def test_language_is_a_normalised_tag(self) -> None:
        options = RenderOptions.model_validate({"language": "zh-cn"})
        assert str(options.language) == "zh-CN"
        with pytest.raises(ValidationError):
            RenderOptions.model_validate({"language": "not a language tag"})

    def test_inline_media_needs_a_willing_profile(self) -> None:
        with pytest.raises(ValidationError):
            RenderRequest(
                format=RenderFormat.TEXT,
                profile=RenderProfile.text(),
                options=RenderOptions(media=MediaMode.INLINE),
            )
        with pytest.raises(ValidationError):
            RenderRequest(
                format=RenderFormat.MARKDOWN,
                profile=RenderProfile.markdown(),
                options=RenderOptions(media=MediaMode.INLINE),
            )

    def test_inline_media_needs_image_capability(self) -> None:
        profile = RenderProfile(
            capability=RenderCapability(modalities=(RenderModality.TEXT,)),
            max_inline_bytes=1024,
            allows_inline_media=True,
        )
        with pytest.raises(ValidationError):
            RenderRequest(
                format=RenderFormat.TEXT,
                profile=profile,
                options=RenderOptions(media=MediaMode.INLINE),
            )

    @pytest.mark.parametrize("profile", [RenderProfile.html, RenderProfile.feed])
    def test_inline_media_is_allowed_when_the_profile_supports_it(
        self, profile: Callable[[], RenderProfile]
    ) -> None:
        request = RenderRequest(
            profile=profile(),
            options=RenderOptions(media=MediaMode.INLINE),
        )
        assert request.options.media is MediaMode.INLINE

    @pytest.mark.parametrize("media", [MediaMode.LINKED, MediaMode.OMIT])
    def test_linked_and_omitted_media_need_no_capability(self, media: MediaMode) -> None:
        request = RenderRequest(
            format=RenderFormat.TEXT,
            profile=RenderProfile.text(),
            options=RenderOptions(media=media),
        )
        assert request.options.media is media


class TestRenderRequest:
    """The request composes the four values and nothing else."""

    def test_defaults(self) -> None:
        request = RenderRequest()
        assert request.format is RenderFormat.BLOCKS
        assert request.scope == RenderScope.document()
        assert request.profile == RenderProfile.blocks()
        assert request.options == RenderOptions()

    def test_extra_fields_are_rejected(self) -> None:
        with pytest.raises(ValidationError):
            RenderRequest(template="article.html")  # type: ignore[call-arg]


class TestCacheKey:
    """A key is stable for equal input and sensitive to every component."""

    def test_stable_across_equal_construction(self) -> None:
        first = RenderRequest()
        second = RenderRequest.model_validate_json(first.model_dump_json())
        assert first.cache_material(VERSION) == second.cache_material(VERSION)
        assert first.cache_key(VERSION) == second.cache_key(VERSION)

    def test_uuid_and_string_version_agree(self) -> None:
        request = RenderRequest()
        assert request.cache_key(VERSION) == request.cache_key(str(VERSION))

    def test_version_is_part_of_the_key(self) -> None:
        request = RenderRequest()
        assert request.cache_key(VERSION) != request.cache_key(OTHER_VERSION)
        assert str(VERSION) in request.cache_material(VERSION)

    @pytest.mark.parametrize("changed", CACHE_VARIANTS)
    def test_every_component_changes_the_key(self, changed: RenderRequest) -> None:
        assert changed.cache_key(VERSION) != RenderRequest().cache_key(VERSION)

    def test_key_shape(self) -> None:
        key = RenderRequest().cache_key(VERSION)
        assert len(key) == 64
        assert set(key) <= set("0123456789abcdef")

    def test_empty_version_is_rejected(self) -> None:
        with pytest.raises(ValueError):
            RenderRequest().cache_key("")


class TestMediaRequirement:
    """Media is typed, absolute and normalised."""

    def test_valid(self) -> None:
        requirement = MediaRequirement.model_validate(
            {
                "media_id": MEDIA,
                "url": MEDIA_URL,
                "content_type": "Image/PNG",
                "alt": "Architecture",
            }
        )
        assert requirement.content_type == "image/png"
        assert requirement.alt == "Architecture"
        assert str(requirement.url) == MEDIA_URL

    def test_alt_is_optional(self) -> None:
        requirement = MediaRequirement(
            media_id=MEDIA, url=HttpUrl(MEDIA_URL), content_type="image/png"
        )
        assert requirement.alt is None

    def test_relative_url_is_rejected(self) -> None:
        with pytest.raises(ValidationError):
            MediaRequirement.model_validate(
                {"media_id": MEDIA, "url": "/media/architecture.png", "content_type": "image/png"}
            )

    def test_content_type_must_be_a_media_type(self) -> None:
        with pytest.raises(ValidationError):
            MediaRequirement.model_validate(
                {"media_id": MEDIA, "url": MEDIA_URL, "content_type": "not-a-media-type"}
            )

    def test_alt_is_bounded(self) -> None:
        with pytest.raises(ValidationError):
            MediaRequirement(
                media_id=MEDIA,
                url=HttpUrl(MEDIA_URL),
                content_type="image/png",
                alt="x" * (MediaRequirement.MAX_ALT_LENGTH + 1),
            )


class TestRenderedFragment:
    """The fragment is typed, bounded and honest about what it carries."""

    def test_empty_body_is_allowed(self) -> None:
        fragment = RenderedFragment(body="", plain_text="")
        assert fragment.body == ""
        assert fragment.media == ()
        assert fragment.warnings == ()
        assert not fragment.has_plain_text()

    def test_for_text_sets_the_plain_projection(self) -> None:
        fragment = RenderedFragment.for_text("hello")
        assert fragment.body == "hello"
        assert fragment.plain_text == "hello"
        assert fragment.has_plain_text()

    def test_media_is_bounded(self) -> None:
        requirements = tuple(
            MediaRequirement(
                media_id=UUID(int=index + 1),
                url=HttpUrl(MEDIA_URL),
                content_type="image/png",
            )
            for index in range(RenderedFragment.MAX_MEDIA + 1)
        )
        with pytest.raises(ValidationError):
            RenderedFragment(body="x", plain_text="x", media=requirements)

    def test_media_is_unique_by_id(self) -> None:
        with pytest.raises(ValidationError):
            RenderedFragment(
                body="x",
                plain_text="x",
                media=(MEDIA_REQUIREMENT, MEDIA_REQUIREMENT),
            )

    def test_warnings_are_bounded(self) -> None:
        with pytest.raises(ValidationError):
            RenderedFragment(
                body="x",
                plain_text="x",
                warnings=tuple("warning" for _ in range(RenderedFragment.MAX_WARNINGS + 1)),
            )
        with pytest.raises(ValidationError):
            RenderedFragment(
                body="x",
                plain_text="x",
                warnings=("x" * (RenderedFragment.MAX_WARNING_LENGTH + 1),),
            )
        with pytest.raises(ValidationError):
            RenderedFragment(body="x", plain_text="x", warnings=("   ",))


class TestNoSharedState:
    """The values are immutable and the module holds no mutable globals."""

    MODELS = (
        RenderScope,
        RenderCapability,
        RenderProfile,
        RenderOptions,
        RenderRequest,
        MediaRequirement,
        RenderedFragment,
    )

    @pytest.mark.parametrize("model", MODELS)
    def test_models_are_frozen(self, model: type[BaseModel]) -> None:
        assert model.model_config.get("frozen") is True

    def test_assignment_is_rejected(self) -> None:
        profile = RenderProfile.text()
        with pytest.raises(ValidationError):
            profile.max_inline_bytes = 10

    def test_named_profiles_are_values_not_singletons(self) -> None:
        first = RenderProfile.html()
        second = RenderProfile.html()
        assert first == second
        assert first is not second

    def test_modalities_are_an_immutable_tuple(self) -> None:
        assert isinstance(RenderProfile.html().modalities(), tuple)

    def test_defaults_are_not_shared_between_instances(self) -> None:
        first = RenderedFragment(body="a", plain_text="a")
        second = RenderedFragment(body="b", plain_text="b")
        assert first.media == () and second.media == ()
        assert first.warnings == () and second.warnings == ()

    def test_module_holds_no_mutable_globals(self) -> None:
        mutable = {
            name: value
            for name, value in vars(rendering).items()
            if not name.startswith("__") and isinstance(value, (dict, list, set))
        }
        assert mutable == {}

    def test_module_defines_no_free_functions(self) -> None:
        functions = [
            name
            for name, value in vars(rendering).items()
            if not name.startswith("__")
            and inspect.isfunction(value)
            and value.__module__ == rendering.__name__
        ]
        assert functions == []


class TestJsonRoundTrip:
    """Every value survives serialisation unchanged."""

    @pytest.mark.parametrize(
        "value",
        ROUND_TRIP_VALUES,
        ids=[type(value).__name__ for value in ROUND_TRIP_VALUES],
    )
    def test_round_trip(self, value: BaseModel) -> None:
        restored = type(value).model_validate_json(value.model_dump_json())
        assert restored == value
