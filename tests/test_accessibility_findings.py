# tests/test_accessibility_findings.py
"""The publish-time findings: pure, code-based, and only fixable defects.

Every case builds real blocks through the domain model, so the checks run
against the same shapes a version stores. A finding names a block and a code;
the translated sentence belongs to the adapter, never to the domain.
"""

from __future__ import annotations

from uuid import uuid4

import pytest
from pydantic import ValidationError

from rhosocial.cms.domain.accessibility import (
    AccessibilityGate,
    AccessibilityReport,
    FindingCode,
    FindingSeverity,
)
from rhosocial.cms.domain.blocks import (
    AudioBlock,
    BlockList,
    ChemistryBlock,
    DocumentBlock,
    HeadingBlock,
    ImageBlock,
    LatexBlock,
    MermaidBlock,
    ParagraphBlock,
    TableBlock,
    TextNode,
    VideoBlock,
)


def blocks(*items: object) -> BlockList:
    return BlockList.model_validate(items)


def paragraph(block_id: str = "p-1", text: str = "prose") -> ParagraphBlock:
    return ParagraphBlock.model_validate(
        {"id": block_id, "content": [TextNode.model_validate({"text": text})]}
    )


def heading(block_id: str, level: int, text: str = "Heading") -> HeadingBlock:
    return HeadingBlock.model_validate(
        {"id": block_id, "level": level, "content": [TextNode.model_validate({"text": text})]}
    )


def table(block_id: str = "t-1", *, header: bool = True, name: str | None = None) -> TableBlock:
    payload: dict[str, object] = {
        "id": block_id,
        "header": ["A", "B"] if header else [],
        "rows": [["1", "2"]],
    }
    if name is not None:
        payload["name"] = name
    return TableBlock.model_validate(payload)


class TestHeadingHierarchy:
    def test_a_skip_is_a_warning_at_the_heading(self) -> None:
        report = AccessibilityReport.evaluate(blocks(paragraph(), heading("h-1", 3)))
        finding = report.findings[0]
        assert finding.code is FindingCode.HEADING_LEVEL_SKIPPED
        assert finding.block_id == "h-1"
        assert finding.severity is FindingSeverity.WARNING
        assert finding.params == {"from": "1", "to": "3"}

    def test_a_step_down_by_one_is_fine(self) -> None:
        report = AccessibilityReport.evaluate(blocks(heading("h-1", 2), heading("h-2", 3)))
        assert report.findings == ()

    def test_an_authored_h1_is_flagged_once(self) -> None:
        report = AccessibilityReport.evaluate(blocks(heading("h-1", 1)))
        assert [finding.code for finding in report.findings] == [
            FindingCode.HEADING_LEVEL_ONE_IN_CONTENT
        ]

    def test_after_a_deep_heading_a_shallow_one_is_not_a_skip(self) -> None:
        report = AccessibilityReport.evaluate(
            blocks(heading("h-1", 2), heading("h-2", 4), heading("h-3", 2))
        )
        skips = [
            finding
            for finding in report.findings
            if finding.code is FindingCode.HEADING_LEVEL_SKIPPED
        ]
        assert [finding.block_id for finding in skips] == ["h-2"]


class TestTables:
    def test_a_headerless_table_warns(self) -> None:
        report = AccessibilityReport.evaluate(blocks(table(header=False)))
        assert FindingCode.TABLE_NO_HEADER in report.codes()
        finding = next(f for f in report.findings if f.code is FindingCode.TABLE_NO_HEADER)
        assert finding.params == {"rows": "1"}

    def test_a_header_removes_the_header_finding(self) -> None:
        report = AccessibilityReport.evaluate(blocks(table()))
        assert FindingCode.TABLE_NO_HEADER not in report.codes()

    def test_every_table_is_numbered_so_a_missing_caption_warns(self) -> None:
        report = AccessibilityReport.evaluate(blocks(table()))
        assert FindingCode.TABLE_NO_CAPTION in report.codes()

    def test_an_authored_caption_satisfies_the_caption_check(self) -> None:
        block = TableBlock.model_validate(
            {"id": "t-1", "header": ["A"], "rows": [["1"]], "caption": "Symbols"}
        )
        report = AccessibilityReport.evaluate(blocks(block))
        assert report.findings == ()


class TestMediaAndDocuments:
    def test_audio_without_a_transcript_warns(self) -> None:
        block = AudioBlock.model_validate({"id": "a-1", "media_id": str(uuid4()), "title": "Talk"})
        report = AccessibilityReport.evaluate(blocks(block))
        assert [finding.code for finding in report.findings] == [FindingCode.AUDIO_NO_TRANSCRIPT]

    def test_video_without_a_transcript_warns(self) -> None:
        block = VideoBlock.model_validate({"id": "v-1", "media_id": str(uuid4()), "title": "Demo"})
        report = AccessibilityReport.evaluate(blocks(block))
        assert {finding.code for finding in report.findings} == {
            FindingCode.VIDEO_NO_CAPTIONS,
            FindingCode.VIDEO_NO_TRANSCRIPT,
        }

    def test_pdf_without_a_description_warns(self) -> None:
        block = DocumentBlock.model_validate(
            {
                "id": "d-1",
                "media_id": str(uuid4()),
                "display_name": "Report.pdf",
            }
        )
        report = AccessibilityReport.evaluate(blocks(block))
        assert [finding.code for finding in report.findings] == [FindingCode.PDF_NO_DESCRIPTION]


class TestGateAndAcknowledgement:
    def test_a_clean_report_refuses_nothing(self) -> None:
        report = AccessibilityReport.evaluate(blocks(paragraph()))
        for gate in AccessibilityGate:
            assert not report.refuses(gate, frozenset())

    def test_warn_reports_but_never_refuses(self) -> None:
        report = AccessibilityReport.evaluate(blocks(table(header=False)))
        assert not report.refuses(AccessibilityGate.WARN, frozenset())
        assert not report.refuses(AccessibilityGate.OFF, frozenset())

    def test_block_refuses_until_every_warning_code_is_acknowledged(self) -> None:
        report = AccessibilityReport.evaluate(blocks(table(header=False)))
        assert report.refuses(AccessibilityGate.BLOCK, frozenset())
        assert report.unacknowledged(frozenset()) == report.warnings()
        assert not report.refuses(AccessibilityGate.BLOCK, report.codes())

    def test_one_acknowledgement_covers_the_code(self) -> None:
        report = AccessibilityReport.evaluate(
            blocks(table(header=False), table("t-2", header=False))
        )
        assert len(report.warnings()) == 4
        assert report.refuses(AccessibilityGate.BLOCK, frozenset({FindingCode.TABLE_NO_HEADER}))
        assert not report.refuses(AccessibilityGate.BLOCK, report.codes())

    def test_the_gate_vocabulary_is_closed(self) -> None:
        assert AccessibilityGate.parse(" BLOCK ") is AccessibilityGate.BLOCK
        with pytest.raises(ValueError, match="accessibility gate"):
            AccessibilityGate.parse("strict")


class TestReportShape:
    def test_findings_are_in_document_order(self) -> None:
        report = AccessibilityReport.evaluate(
            blocks(
                heading("h-1", 3),
                table(header=False),
                paragraph(),
                AudioBlock.model_validate({"id": "a-1", "media_id": str(uuid4()), "title": "Talk"}),
            )
        )
        assert [finding.block_id for finding in report.findings] == ["h-1", "t-1", "t-1", "a-1"]

    def test_for_block_returns_only_that_block(self) -> None:
        report = AccessibilityReport.evaluate(blocks(table(header=False, name="symbols")))
        assert len(report.for_block("t-1")) == 2
        assert report.for_block("nope") == ()

    def test_a_document_with_no_blocks_has_no_findings(self) -> None:
        assert AccessibilityReport.evaluate(BlockList.empty()).findings == ()


class TestFieldFindings:
    """The checks that only fire once the block carries the field."""

    def test_a_numbered_formula_without_speech_warns(self) -> None:
        block = LatexBlock.model_validate(
            {
                "id": "m-1",
                "name": "radical-tower",
                "content": [TextNode.model_validate({"text": "K_0 \\subset K_1"})],
            }
        )
        report = AccessibilityReport.evaluate(blocks(block))
        assert [finding.code for finding in report.findings] == [FindingCode.MATH_NO_SPEECH]

    def test_an_unnumbered_formula_is_not_warned(self) -> None:
        block = LatexBlock.model_validate(
            {"id": "m-1", "content": [TextNode.model_validate({"text": "x^2"})]}
        )
        assert AccessibilityReport.evaluate(blocks(block)).findings == ()

    def test_a_numbered_formula_with_speech_is_quiet(self) -> None:
        block = LatexBlock.model_validate(
            {
                "id": "m-1",
                "name": "radical-tower",
                "speech": "K zero is contained in K one",
                "content": [TextNode.model_validate({"text": "K_0 \\subset K_1"})],
            }
        )
        assert AccessibilityReport.evaluate(blocks(block)).findings == ()

    def test_a_reaction_without_speech_warns(self) -> None:
        block = ChemistryBlock.model_validate(
            {"id": "c-1", "kind": "reaction", "source": "2H2 + O2 -> 2H2O"}
        )
        report = AccessibilityReport.evaluate(blocks(block))
        assert [finding.code for finding in report.findings] == [FindingCode.CHEM_NO_SPEECH]
        assert report.findings[0].params == {"kind": "reaction"}

    def test_a_structure_with_alt_needs_no_speech(self) -> None:
        block = ChemistryBlock.model_validate(
            {
                "id": "c-1",
                "kind": "structure",
                "source": "CCO",
                "notation": "smiles",
                "alt": "Ethanol",
            }
        )
        assert AccessibilityReport.evaluate(blocks(block)).findings == ()

    def test_a_structure_without_alt_is_refused_by_the_model(self) -> None:
        # The structure's alt is a hard model requirement, so the gate never
        # needs to warn about it: an unreadable structure cannot be stored.
        with pytest.raises(ValidationError, match="requires alt text"):
            ChemistryBlock.model_validate(
                {"id": "c-1", "kind": "structure", "source": "CCO", "notation": "smiles"}
            )

    def test_a_diagram_without_a_description_warns(self) -> None:
        block = MermaidBlock.model_validate(
            {"id": "mm-1", "content": [TextNode.model_validate({"text": "graph TD; A-->B"})]}
        )
        report = AccessibilityReport.evaluate(blocks(block))
        assert [finding.code for finding in report.findings] == [FindingCode.DIAGRAM_NO_DESCRIPTION]

    def test_a_diagram_with_speech_is_quiet(self) -> None:
        block = MermaidBlock.model_validate(
            {
                "id": "mm-1",
                "speech": "A flows to B",
                "content": [TextNode.model_validate({"text": "graph TD; A-->B"})],
            }
        )
        assert AccessibilityReport.evaluate(blocks(block)).findings == ()

    def test_a_long_alt_is_a_suggestion_for_a_description(self) -> None:
        block = ImageBlock.model_validate({"id": "i-1", "media_id": str(uuid4()), "alt": "x" * 126})
        report = AccessibilityReport.evaluate(blocks(block))
        assert [finding.code for finding in report.findings] == [FindingCode.IMAGE_NO_DESCRIPTION]
        assert report.findings[0].severity is FindingSeverity.SUGGESTION
        assert report.warnings() == ()

    def test_a_short_alt_needs_no_description(self) -> None:
        block = ImageBlock.model_validate(
            {"id": "i-1", "media_id": str(uuid4()), "alt": "A red square"}
        )
        assert AccessibilityReport.evaluate(blocks(block)).findings == ()

    def test_a_large_table_without_speech_warns(self) -> None:
        rows = tuple(tuple(f"cell {r}.{c}" for c in range(6)) for r in range(9))
        block = TableBlock.model_validate(
            {"id": "t-1", "header": [f"h{c}" for c in range(6)], "rows": rows, "caption": "Numbers"}
        )
        report = AccessibilityReport.evaluate(blocks(block))
        assert [finding.code for finding in report.findings] == [FindingCode.TABLE_LARGE_NO_SUMMARY]
        assert report.findings[0].params == {"rows": "9", "columns": "6"}

    def test_a_large_table_with_speech_is_quiet(self) -> None:
        rows = tuple(tuple(f"cell {r}.{c}" for c in range(6)) for r in range(9))
        block = TableBlock.model_validate(
            {
                "id": "t-1",
                "header": [f"h{c}" for c in range(6)],
                "rows": rows,
                "caption": "Numbers",
                "speech": "Nine rows of six values",
            }
        )
        assert AccessibilityReport.evaluate(blocks(block)).findings == ()

    def test_the_guidance_fields_are_absent_from_a_plain_payload(self) -> None:
        plain = TableBlock.model_validate({"id": "t-1", "header": ["A"], "rows": [["1"]]})
        dumped = plain.model_dump(mode="json")
        assert "speech" not in dumped
        assert "description" not in dumped
        assert "alternative_id" not in dumped
