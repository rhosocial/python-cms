# tests/test_new_blocks.py
"""The media, chemistry, card and layout additions to the block vocabulary.

Every new member is a frozen, bounded, self-validating payload: a media block
references its asset by id only, a chemistry block enforces its kind's
cross-field rules, a card is an ordinary block usable inside a group, and the
table carries presentational emphasis and column alignment. The projections
of the text adapter and the domain linearisation are exercised with hostile
input, so a payload can never escape the syntax it was given.
"""

from __future__ import annotations

from uuid import UUID

import pytest
from pydantic import ValidationError

from rhosocial.cms.adapters.text.render import BlockTextRenderer
from rhosocial.cms.domain import (
    AudioBlock,
    BaseBlock,
    BlockAlign,
    BlockList,
    CaptionTrack,
    CardBlock,
    ChemistryBlock,
    ChemistryKind,
    DocumentBlock,
    FileBlock,
    GroupBlock,
    GroupLayout,
    LabelRules,
    LayoutRules,
    MediaRules,
    ParagraphBlock,
    StructureNotation,
    TableBlock,
    TableColumnAlign,
    TextNode,
    VideoBlock,
)

MEDIA = UUID("018f4a1e-0000-7000-8000-000000000301")
POSTER = UUID("018f4a1e-0000-7000-8000-000000000302")


class Sample:
    """Deterministic builders for the new block types."""

    @staticmethod
    def audio(**updates: object) -> AudioBlock:
        values: dict[str, object] = {
            "id": "a1",
            "media_id": MEDIA,
            "title": "Theme song",
        }
        return AudioBlock.model_validate(values | updates)

    @staticmethod
    def video(**updates: object) -> VideoBlock:
        values: dict[str, object] = {
            "id": "v1",
            "media_id": MEDIA,
            "title": "Walkthrough",
        }
        return VideoBlock.model_validate(values | updates)

    @staticmethod
    def file(**updates: object) -> FileBlock:
        values: dict[str, object] = {
            "id": "f1",
            "media_id": MEDIA,
            "display_name": "Release bundle",
        }
        return FileBlock.model_validate(values | updates)

    @staticmethod
    def document(**updates: object) -> DocumentBlock:
        values: dict[str, object] = {
            "id": "d1",
            "media_id": MEDIA,
            "display_name": "Manual",
        }
        return DocumentBlock.model_validate(values | updates)

    @staticmethod
    def reaction(**updates: object) -> ChemistryBlock:
        values: dict[str, object] = {
            "id": "c1",
            "kind": ChemistryKind.REACTION,
            "source": "2H2 + O2 -> 2H2O",
        }
        return ChemistryBlock.model_validate(values | updates)

    @staticmethod
    def formula(**updates: object) -> ChemistryBlock:
        values: dict[str, object] = {
            "id": "c1",
            "kind": ChemistryKind.FORMULA,
            "source": "H2O",
        }
        return ChemistryBlock.model_validate(values | updates)

    @staticmethod
    def structure(**updates: object) -> ChemistryBlock:
        values: dict[str, object] = {
            "id": "c2",
            "kind": ChemistryKind.STRUCTURE,
            "source": "CC(=O)O",
            "notation": StructureNotation.SMILES,
            "alt": "Acetic acid, two carbon atoms",
        }
        return ChemistryBlock.model_validate(values | updates)

    @staticmethod
    def card(**updates: object) -> CardBlock:
        values: dict[str, object] = {
            "id": "k1",
            "title": (TextNode(text="Team plan"),),
            "body": (TextNode(text="Everything in Basic, plus reviews."),),
        }
        return CardBlock.model_validate(values | updates)

    @staticmethod
    def text(value: str = "Text.", **updates: object) -> ParagraphBlock:
        values: dict[str, object] = {"id": "p1", "content": (TextNode(text=value),)}
        return ParagraphBlock.model_validate(values | updates)

    @staticmethod
    def nested(levels: int, leaf: BaseBlock) -> GroupBlock:
        """``levels`` groups around one leaf, innermost named after its level."""
        block: object = leaf
        for level in range(levels, 0, -1):
            block = GroupBlock.model_validate(
                {"id": f"g{level}", "type": "group", "blocks": [block]}
            )
        assert isinstance(block, GroupBlock)
        return block


class TestMediaBlocks:
    """Media is referenced by id; the display metadata is bounded."""

    def test_an_audio_block_carries_its_title_and_transcript(self) -> None:
        block = Sample.audio(transcript="Spoken words.", duration=30)

        assert block.plain_text.startswith(f"Audio: Theme song (media: {MEDIA})")
        assert "Spoken words." in block.plain_text
        assert block.duration == 30

    def test_a_media_id_is_required_and_is_a_uuid(self) -> None:
        for builder in (Sample.audio, Sample.video, Sample.file, Sample.document):
            with pytest.raises(ValidationError):
                builder(media_id=None)
            with pytest.raises(ValidationError):
                builder(media_id="media/theme.mp3")
            with pytest.raises(ValidationError):
                builder(media_id="https://example.test/theme.mp3")

    def test_a_media_block_cannot_carry_a_path_or_a_url(self) -> None:
        with pytest.raises(ValidationError):
            AudioBlock.model_validate(
                {
                    "id": "a1",
                    "type": "audio",
                    "media_id": MEDIA,
                    "title": "Theme",
                    "src": "theme.mp3",
                }
            )

    def test_titles_are_bounded_and_single_line(self) -> None:
        accepted = Sample.audio(title="x" * LabelRules.MAX_LENGTH)
        assert len(accepted.title) == LabelRules.MAX_LENGTH
        for reject in ("x" * (LabelRules.MAX_LENGTH + 1), "two\nlines", "   "):
            with pytest.raises(ValidationError):
                Sample.audio(title=reject)

    def test_a_transcript_is_optional_bounded_and_visible(self) -> None:
        assert Sample.audio().transcript is None
        assert Sample.audio(transcript="x" * 20_000).transcript is not None
        for reject in ("x" * 20_001, "   "):
            with pytest.raises(ValidationError):
                Sample.audio(transcript=reject)

    def test_a_duration_is_positive_and_bounded(self) -> None:
        assert Sample.video(duration=1).duration == 1
        assert Sample.video(duration=MediaRules.MAX_DURATION).duration == MediaRules.MAX_DURATION
        for reject in (0, -5, MediaRules.MAX_DURATION + 1):
            with pytest.raises(ValidationError):
                Sample.video(duration=reject)

    def test_a_video_poster_is_optional_and_by_id(self) -> None:
        assert Sample.video().poster_media_id is None
        assert Sample.video(poster_media_id=POSTER).poster_media_id == POSTER
        with pytest.raises(ValidationError):
            Sample.video(poster_media_id="poster.png")

    def test_a_captions_track_needs_a_real_language_tag(self) -> None:
        for language in ("en", "en-GB", "zh-CN", "pt-BR", "und"):
            track = CaptionTrack(language=language, label="English")
            assert track.language == language
        with pytest.raises(ValidationError):
            CaptionTrack(language="en_US", label="English")
        with pytest.raises(ValidationError):
            CaptionTrack(language="e", label="English")
        with pytest.raises(ValidationError):
            CaptionTrack(language="12", label="English")
        with pytest.raises(ValidationError):
            CaptionTrack(language="en-", label="English")

    def test_a_captions_label_is_bounded(self) -> None:
        with pytest.raises(ValidationError):
            CaptionTrack(language="en", label="x" * (LabelRules.MAX_LENGTH + 1))

    def test_file_metadata_is_optional_and_bounded(self) -> None:
        assert Sample.file().mime_type is None
        assert Sample.file(mime_type="Application/PDF").mime_type == "application/pdf"
        assert Sample.file(byte_size=0).byte_size == 0
        assert Sample.file(byte_size=MediaRules.MAX_BYTES).byte_size == MediaRules.MAX_BYTES
        for updates in (
            {"mime_type": "not a media type"},
            {"byte_size": -1},
            {"byte_size": MediaRules.MAX_BYTES + 1},
            {"description": "   "},
            {"description": "x" * (MediaRules.MAX_DESCRIPTION + 1)},
        ):
            with pytest.raises(ValidationError):
                Sample.file(**updates)

    def test_a_pdf_page_count_is_bounded(self) -> None:
        assert Sample.document().page_count is None
        assert Sample.document(page_count=1).page_count == 1
        for reject in (0, -1, MediaRules.MAX_PAGES + 1):
            with pytest.raises(ValidationError):
                Sample.document(page_count=reject)

    def test_media_blocks_round_trip_through_json(self) -> None:
        blocks = BlockList(
            root=(
                Sample.audio(transcript="Spoken.", duration=30),
                Sample.video(
                    captions=CaptionTrack(language="en", label="English"), poster_media_id=POSTER
                ),
                Sample.file(mime_type="application/zip", byte_size=10, description="Bundle."),
                Sample.document(page_count=3, description="Manual."),
            )
        )

        assert BlockList.model_validate(blocks.model_dump(mode="json")) == blocks


class TestChemistryBlock:
    """The kind decides which fields the block can and must carry."""

    def test_a_reaction_and_a_formula_are_single_line(self) -> None:
        with pytest.raises(ValidationError):
            Sample.reaction(source="2H2 + O2\n-> 2H2O")
        with pytest.raises(ValidationError):
            Sample.formula(source="H2O\nH2O")

    def test_a_structure_requires_its_notation_and_alt_text(self) -> None:
        valid = Sample.structure()
        assert valid.notation is StructureNotation.SMILES
        assert valid.alt
        with pytest.raises(ValidationError):
            Sample.structure(notation=None)
        with pytest.raises(ValidationError):
            Sample.structure(alt=None)
        with pytest.raises(ValidationError):
            Sample.structure(alt="   ")

    def test_the_other_kinds_forbid_a_notation_and_alt_text(self) -> None:
        with pytest.raises(ValidationError):
            Sample.reaction(notation=StructureNotation.SMILES)
        with pytest.raises(ValidationError):
            Sample.reaction(alt="A drawing")
        with pytest.raises(ValidationError):
            Sample.formula(notation=StructureNotation.INCHI)
        with pytest.raises(ValidationError):
            Sample.formula(alt="A drawing")

    def test_conditions_belong_to_a_reaction_only(self) -> None:
        assert Sample.reaction(conditions="298 K, catalyst").conditions == "298 K, catalyst"
        with pytest.raises(ValidationError):
            Sample.formula(conditions="298 K")
        with pytest.raises(ValidationError):
            Sample.structure(conditions="298 K")

    def test_the_source_is_required_and_bounded(self) -> None:
        for reject in ("   ", "x" * 20_001):
            with pytest.raises(ValidationError):
                Sample.reaction(source=reject)

    def test_a_molfile_keeps_its_own_lines(self) -> None:
        molfile = "C2H4O2\n\n  2  1  0  0  0  0  0  0  0  0999 V2000\nM  END"
        block = Sample.structure(notation=StructureNotation.MOLFILE, source=molfile)

        assert block.source == molfile

    def test_a_compound_name_is_free_text_not_the_block_alias(self) -> None:
        block = Sample.structure(name="acid-1", compound_name="Acetic acid")

        assert block.name == "acid-1"
        assert block.compound_name == "Acetic acid"
        with pytest.raises(ValidationError):
            Sample.structure(compound_name="Acetic acid\nEthanoic acid")

    def test_duplicate_compound_names_do_not_collide(self) -> None:
        first = Sample.structure(id="c1", compound_name="Acetic acid")
        second = Sample.structure(id="c2", compound_name="Acetic acid")

        assert len(BlockList(root=(first, second))) == 2

    def test_chemistry_round_trips_through_json(self) -> None:
        blocks = BlockList(
            root=(
                Sample.reaction(conditions="298 K", caption="Combustion."),
                Sample.formula(id="c3", source="H2O"),
                Sample.structure(compound_name="Acetic acid"),
            )
        )

        assert BlockList.model_validate(blocks.model_dump(mode="json")) == blocks


class TestLayoutHints:
    """A container reads width and align; an ordinary payload stays unchanged."""

    def test_a_group_child_carries_a_width_and_an_align(self) -> None:
        child = Sample.card(width=2.5, align=BlockAlign.CENTER)
        group = GroupBlock(id="g1", layout=GroupLayout.ROW, blocks=(child,))

        payload = group.model_dump(mode="json")
        restored = BlockList.model_validate([payload]).root[0]

        assert payload["blocks"][0]["width"] == 2.5
        assert payload["blocks"][0]["align"] == "center"
        assert isinstance(restored, GroupBlock)
        assert restored.blocks[0].width == 2.5
        assert restored.blocks[0].align is BlockAlign.CENTER

    def test_an_unset_hint_stays_out_of_the_payload(self) -> None:
        paragraph = Sample.text()

        assert "width" not in paragraph.model_dump(mode="json")
        assert "align" not in paragraph.model_dump()
        assert paragraph.model_dump(mode="json") == {
            "id": "p1",
            "name": None,
            "meta": {},
            "type": "paragraph",
            "content": [{"kind": "text", "text": "Text."}],
        }

    def test_a_width_is_a_bounded_relative_weight(self) -> None:
        assert Sample.text(width=LayoutRules.MIN_WIDTH).width == LayoutRules.MIN_WIDTH
        assert Sample.text(width=LayoutRules.MAX_WIDTH).width == LayoutRules.MAX_WIDTH
        for reject in (0, -1, LayoutRules.MIN_WIDTH / 2, LayoutRules.MAX_WIDTH + 0.5):
            with pytest.raises(ValidationError):
                Sample.text(width=reject)

    def test_align_is_a_closed_vocabulary(self) -> None:
        for value in ("start", "center", "end", "stretch"):
            assert Sample.text(align=value).align is BlockAlign(value)
        with pytest.raises(ValidationError):
            Sample.text(align="left")

    def test_a_hint_survives_a_document_round_trip(self) -> None:
        blocks = BlockList(
            root=(
                GroupBlock(
                    id="g1",
                    blocks=(
                        Sample.audio(width=2.0, align=BlockAlign.START),
                        Sample.text(align=BlockAlign.STRETCH),
                    ),
                ),
            )
        )

        assert BlockList.model_validate(blocks.model_dump(mode="json")) == blocks


class TestCardBlock:
    """A card is an ordinary block: two inline ASTs and optional extras."""

    def test_title_body_and_eyebrow_are_inline_asts(self) -> None:
        card = Sample.card(
            eyebrow="Pro",
            link_url="https://example.test/pro",
            link_label="Choose Pro",
        )

        assert card.title_text == "Team plan"
        assert card.body_text == "Everything in Basic, plus reviews."
        assert card.plain_text == ("Pro\nTeam plan\nEverything in Basic, plus reviews.\nChoose Pro")

    def test_the_title_and_body_need_visible_text(self) -> None:
        for update in ({"title": ()}, {"title": (TextNode(text="   "),)}, {"body": ()}):
            with pytest.raises(ValidationError):
                Sample.card(**update)

    def test_an_image_needs_alt_text_and_alt_needs_an_image(self) -> None:
        with pytest.raises(ValidationError):
            Sample.card(image_media_id=MEDIA)
        with pytest.raises(ValidationError):
            Sample.card(image_alt="A chart")
        card = Sample.card(image_media_id=MEDIA, image_alt="A chart")
        assert card.image_media_id == MEDIA
        with pytest.raises(ValidationError):
            Sample.card(image_media_id="chart.png", image_alt="A chart")

    def test_a_link_is_an_address_and_a_label_together(self) -> None:
        with pytest.raises(ValidationError):
            Sample.card(link_url="https://example.test/buy")
        with pytest.raises(ValidationError):
            Sample.card(link_label="Buy")
        card = Sample.card(link_url="https://example.test/buy", link_label="Buy")
        assert str(card.link_url) == "https://example.test/buy"
        with pytest.raises(ValidationError):
            Sample.card(link_url="javascript:alert(1)", link_label="Buy")

    def test_a_card_is_a_normal_block_inside_a_group(self) -> None:
        blocks = BlockList(
            root=(
                GroupBlock(
                    id="g1",
                    layout=GroupLayout.ROW,
                    blocks=(
                        Sample.card(id="k1"),
                        Sample.card(id="k2", eyebrow="Team"),
                    ),
                ),
                Sample.text(),
            )
        )

        assert blocks.ids() == ("g1", "k1", "k2", "p1")
        assert blocks.by_id("k2").plain_text.startswith("Team")
        assert blocks.range(1, 3).ids() == ("k1", "k2")

    def test_a_duplicate_card_id_is_rejected(self) -> None:
        with pytest.raises(ValidationError):
            BlockList(
                root=(
                    GroupBlock(id="g1", blocks=(Sample.card(id="k1"),)),
                    Sample.card(id="k1"),
                )
            )


class TestTableLayout:
    """Emphasis and alignment are presentational; the shape still validates."""

    def test_emphasis_rows_point_at_data_rows(self) -> None:
        table = TableBlock(
            id="t1",
            header=("Plan", "Price"),
            rows=(("Basic", "0"), ("Team", "12")),
            emphasis_rows=(1,),
        )

        assert table.emphasis_rows == (1,)
        with pytest.raises(ValidationError):
            TableBlock(id="t1", header=("A",), rows=(("1",),), emphasis_rows=(1,))
        with pytest.raises(ValidationError):
            TableBlock(id="t1", header=("A",), rows=(("1",),), emphasis_rows=(-1,))
        with pytest.raises(ValidationError):
            TableBlock(id="t1", header=("A",), rows=(("1", "2"),), emphasis_rows=(0, 0))

    def test_column_align_matches_the_header_width(self) -> None:
        table = TableBlock(
            id="t1",
            header=("Plan", "Price"),
            rows=(("Basic", "0"),),
            column_align=(TableColumnAlign.START, TableColumnAlign.END),
        )

        assert table.column_align == (TableColumnAlign.START, TableColumnAlign.END)
        with pytest.raises(ValidationError):
            TableBlock(id="t1", header=("A", "B"), rows=(("1", "2"),), column_align=("start",))
        with pytest.raises(ValidationError):
            TableBlock(
                id="t1",
                header=("A", "B"),
                rows=(("1", "2"),),
                column_align=("start", "end", "center"),
            )

    def test_a_headerless_table_uses_the_first_row_width(self) -> None:
        table = TableBlock(
            id="t1",
            rows=(("1", "2", "3"),),
            column_align=(TableColumnAlign.CENTER, TableColumnAlign.START, TableColumnAlign.END),
        )

        assert len(table.column_align) == 3

    def test_column_align_is_a_closed_vocabulary(self) -> None:
        with pytest.raises(ValidationError):
            TableBlock(id="t1", header=("A",), rows=(("1",),), column_align=("left",))

    def test_a_table_round_trips_through_json(self) -> None:
        table = TableBlock(
            id="t1",
            header=("Plan", "Price"),
            rows=(("Basic", "0"), ("Team", "12")),
            emphasis_rows=(1,),
            column_align=(TableColumnAlign.START, TableColumnAlign.END),
        )

        assert TableBlock.model_validate(table.model_dump(mode="json")) == table


class TestVocabularyAndWalkers:
    """Every walker accepts the new members and keeps the tree bounds."""

    def test_every_new_type_is_an_ordinary_union_member(self) -> None:
        blocks = BlockList(
            root=(
                Sample.audio(),
                Sample.video(),
                Sample.file(),
                Sample.document(),
                Sample.reaction(),
                Sample.structure(),
                Sample.card(),
            )
        )

        assert blocks.ids() == ("a1", "v1", "f1", "d1", "c1", "c2", "k1")
        assert blocks.by_id("c2").type == "chemistry"
        assert blocks.range(0, 2).ids() == ("a1", "v1")
        assert BlockList.model_validate(blocks.model_dump(mode="json")) == blocks

    def test_the_depth_bound_still_applies_to_new_members(self) -> None:
        leaf = Sample.card()

        assert len(BlockList(root=(Sample.nested(4, leaf),))) == 1
        with pytest.raises(ValidationError):
            Sample.nested(5, leaf)

    def test_a_range_promotes_a_nested_new_block(self) -> None:
        blocks = BlockList(
            root=(
                GroupBlock(id="g1", blocks=(Sample.audio(id="a1"), Sample.text())),
                Sample.card(id="k1"),
            )
        )

        promoted = blocks.range(1, 3)

        assert promoted.ids() == ("a1", "p1")
        assert promoted.root[0].type == "audio"
        assert promoted.root[1].type == "paragraph"


class TestMediaProjections:
    """Media projects to a labelled link in Markdown and a line in text."""

    def test_markdown_links_each_media_type_by_id(self) -> None:
        blocks = BlockList(root=(Sample.audio(), Sample.video(), Sample.file(), Sample.document()))

        body = BlockTextRenderer.markdown(blocks)

        assert f"[Audio: Theme song](media:{MEDIA})" in body
        assert f"[Video: Walkthrough](media:{MEDIA})" in body
        assert f"[File: Release bundle](media:{MEDIA})" in body
        assert f"[PDF: Manual](media:{MEDIA})" in body

    def test_text_keeps_a_readable_line_per_media_block(self) -> None:
        blocks = BlockList(
            root=(
                Sample.audio(transcript="Spoken words."),
                Sample.file(description="The bundle."),
                Sample.document(page_count=3),
            )
        )

        body = BlockTextRenderer.text(blocks)

        assert f"Audio: Theme song (media: {MEDIA})\nSpoken words." in body
        assert f"File: Release bundle (media: {MEDIA})\nThe bundle." in body
        assert f"PDF: Manual (media: {MEDIA})" in body

    def test_a_hostile_title_cannot_open_a_second_link(self) -> None:
        blocks = BlockList(root=(Sample.audio(title="Theme ](https://evil.test)"),))

        body = BlockTextRenderer.markdown(blocks)

        assert body.startswith("[Audio: Theme \\](https://evil.test)](media:")
        assert body.count("](media:") == 1

    def test_a_hostile_transcript_cannot_open_a_block(self) -> None:
        blocks = BlockList(root=(Sample.audio(transcript="safe\n# heading\n> quote"),))

        body = BlockTextRenderer.markdown(blocks)

        assert "\\# heading" in body
        assert "\\> quote" in body
        assert not any(line.startswith("#") for line in body.split("\n"))


class TestChemistryProjections:
    """Reactions and formulas render as mhchem; structures stay written."""

    def test_a_reaction_renders_as_display_mhchem(self) -> None:
        blocks = BlockList(root=(Sample.reaction(conditions="298 K"),))

        body = BlockTextRenderer.markdown(blocks)

        assert "$$ \\ce{2H2 + O2 -> 2H2O} $$" in body
        assert "Conditions: 298 K" in body

    def test_a_formula_renders_as_display_mhchem(self) -> None:
        blocks = BlockList(root=(Sample.formula(source="H2O"),))

        assert "$$ \\ce{H2O} $$" in BlockTextRenderer.markdown(blocks)

    def test_a_source_carrying_a_dollar_sign_changes_delimiters(self) -> None:
        blocks = BlockList(root=(Sample.formula(source="H2O $ note"),))

        body = BlockTextRenderer.markdown(blocks)

        assert body.startswith("\\[ \\ce{")
        assert "$$" not in body

    def test_a_source_carrying_both_delimiters_degrades_to_a_fence(self) -> None:
        blocks = BlockList(root=(Sample.formula(source="a $ b \\] c"),))

        body = BlockTextRenderer.markdown(blocks)

        assert body.startswith("```chem")
        assert body.endswith("```")

    def test_a_structure_is_named_and_written_never_drawn(self) -> None:
        blocks = BlockList(root=(Sample.structure(compound_name="Acetic acid"),))

        body = BlockTextRenderer.markdown(blocks)

        assert "Acetic acid" in body
        assert "smiles: CC(=O)O" in body
        assert "<svg" not in body
        assert "![" not in body

    def test_a_multiline_notation_keeps_its_lines(self) -> None:
        molfile = "C2H4O2\n  2  1  0  0  0  0  0  0  0  0999 V2000\nM  END"
        blocks = BlockList(root=(Sample.structure(notation="molfile", source=molfile),))

        body = BlockTextRenderer.markdown(blocks)

        assert "molfile:" in body
        assert body.count("```") == 2
        assert "M  END" in body

    def test_text_keeps_the_name_the_source_and_the_alt_text(self) -> None:
        blocks = BlockList(root=(Sample.structure(compound_name="Acetic acid"),))

        body = BlockTextRenderer.text(blocks)

        assert "Acetic acid" in body
        assert "CC(=O)O" in body
        assert "Acetic acid, two carbon atoms" in body

    def test_text_keeps_a_reaction_and_a_formula_readable(self) -> None:
        blocks = BlockList(
            root=(
                Sample.reaction(conditions="298 K"),
                Sample.formula(id="c3", source="H2O"),
            )
        )

        body = BlockTextRenderer.text(blocks)

        assert "2H2 + O2 -> 2H2O" in body
        assert "298 K" in body
        assert "H2O" in body
        assert "$$" not in body

    def test_a_hostile_compound_name_cannot_open_a_block(self) -> None:
        blocks = BlockList(root=(Sample.reaction(compound_name="# not a heading"),))

        body = BlockTextRenderer.markdown(blocks)

        assert "\\# not a heading" in body
        assert not any(line.startswith("#") for line in body.split("\n"))


class TestCardProjections:
    """A card linearises to eyebrow, title, body, image and link."""

    def test_markdown_keeps_the_whole_card(self) -> None:
        card = Sample.card(
            eyebrow="Pro",
            image_media_id=MEDIA,
            image_alt="A chart",
            link_url="https://example.test/buy",
            link_label="Choose Pro",
        )

        body = BlockTextRenderer.markdown(BlockList(root=(card,)))

        assert body.startswith("*Pro*")
        assert "Team plan" in body
        assert "Everything in Basic, plus reviews." in body
        assert f"![A chart](media:{MEDIA})" in body
        assert "[Choose Pro](<https://example.test/buy>)" in body

    def test_text_keeps_the_eyebrow_title_body_and_link_label(self) -> None:
        card = Sample.card(
            eyebrow="Pro",
            link_url="https://example.test/pro",
            link_label="Choose Pro",
        )

        body = BlockTextRenderer.text(BlockList(root=(card,)))

        assert body == "Pro\nTeam plan\nEverything in Basic, plus reviews.\nChoose Pro"

    def test_a_hostile_body_cannot_open_a_block(self) -> None:
        card = Sample.card(body=(TextNode(text="# heading\n| a | b |\n---"),))

        body = BlockTextRenderer.markdown(BlockList(root=(card,)))

        assert "\\# heading" in body
        assert "\\| a | b |" in body
        assert not any(line.startswith("#") for line in body.split("\n"))

    def test_a_hostile_link_label_cannot_close_its_own_bracket(self) -> None:
        card = Sample.card(link_url="https://example.test/buy", link_label="Buy ] now [")

        body = BlockTextRenderer.markdown(BlockList(root=(card,)))

        assert "[Buy \\] now \\[](<https://example.test/buy>)" in body
        assert body.count("](<") == 1

    def test_a_card_inside_a_group_linearises_in_order(self) -> None:
        group = GroupBlock(
            id="g1",
            layout=GroupLayout.ROW,
            blocks=(Sample.card(id="k1", eyebrow="Pro"), Sample.card(id="k2", eyebrow="Team")),
        )

        assert group.plain_text.startswith("Pro")
        assert group.markdown().count("Team") >= 1


class TestGroupLinearisation:
    """The container's own projections cover every new member."""

    def test_plain_text_covers_media_chemistry_and_a_card(self) -> None:
        group = GroupBlock(
            id="g1",
            blocks=(
                Sample.audio(),
                Sample.reaction(),
                Sample.card(),
                Sample.file(description="The bundle."),
            ),
        )

        body = group.plain_text

        assert "Audio: Theme song" in body
        assert "2H2 + O2 -> 2H2O" in body
        assert "Team plan" in body
        assert "The bundle." in body

    def test_markdown_never_drops_a_new_member(self) -> None:
        group = GroupBlock(
            id="g1",
            blocks=(Sample.video(), Sample.structure(), Sample.card()),
        )

        body = group.markdown()

        assert "Video: Walkthrough" in body
        assert "CC(=O)O" in body
        assert "Team plan" in body


class TestTableTextProjections:
    """Emphasis is silent; column alignment shows in the delimiter row."""

    def test_emphasis_does_not_change_the_text(self) -> None:
        plain = TableBlock(id="t1", header=("Plan", "Price"), rows=(("Basic", "0"), ("Team", "12")))
        emphasised = TableBlock(
            id="t1",
            header=("Plan", "Price"),
            rows=(("Basic", "0"), ("Team", "12")),
            emphasis_rows=(1,),
        )

        markdown = BlockTextRenderer.markdown(BlockList(root=(emphasised,)))
        text = BlockTextRenderer.text(BlockList(root=(emphasised,)))

        assert markdown == BlockTextRenderer.markdown(BlockList(root=(plain,)))
        assert text == BlockTextRenderer.text(BlockList(root=(plain,)))

    def test_column_align_shows_in_the_markdown_delimiter_row(self) -> None:
        table = TableBlock(
            id="t1",
            header=("Plan", "Price"),
            rows=(("Basic", "0"),),
            column_align=(TableColumnAlign.START, TableColumnAlign.END),
        )

        markdown = BlockTextRenderer.markdown(BlockList(root=(table,)))

        assert "| Plan | Price |\n| --- | ---: |" in markdown

    def test_a_centered_column_is_marked_both_ways(self) -> None:
        table = TableBlock(
            id="t1",
            header=("Plan", "Price"),
            rows=(("Basic", "0"),),
            column_align=(TableColumnAlign.CENTER, TableColumnAlign.START),
        )

        assert "| :---: | --- |" in BlockTextRenderer.markdown(BlockList(root=(table,)))
