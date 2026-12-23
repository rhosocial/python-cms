# src/rhosocial/cms/domain/accessibility.py
"""Accessibility findings of one immutable version, computed before publishing.

Versions are immutable, so a requirement can never be back-filled into old
snapshots: making a field mandatory in the model would make every version that
predates it unreadable. The rule is therefore *publish-time warnings with an
explicit acknowledgement*, never model-level requirements. This module is the
pure part of that rule: it reads a :class:`BlockList` (plus the numbering plan
the rendering would use) and returns :class:`Finding` values. Recording an
acknowledgement, refusing a publish and rendering the editor panel are the
callers' jobs.

A finding carries a **code** and data, never a message: catalogue keys have to
be literals at every call site, so the adapter maps code to a literal
``gettext`` key and nothing here knows about languages.

Only the checks whose remedy already exists in the block model are emitted:
``math_no_speech`` needs ``LatexBlock.speech``, ``chem_no_speech`` needs
``ChemistryBlock.speech``, ``image_no_description`` and
``diagram_no_description`` need ``description``, ``table_large_no_summary``
needs ``speech``, and ``video_no_captions`` needs a captions media id -- all of
which the block model now carries. A warning an author cannot fix is still
noise, so each check below only fires when the author has a field to fill.
``link_generic`` is not a block finding: repeated generic link text is fixed in
the templates that emit it, not in the content.
"""

from __future__ import annotations

from enum import StrEnum
from typing import ClassVar
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, field_validator

from ..errors import AccessibilityAcknowledgementError
from .blocks import (
    AudioBlock,
    BlockId,
    BlockList,
    ChemistryBlock,
    ChemistryKind,
    DocumentBlock,
    HeadingBlock,
    ImageBlock,
    LatexBlock,
    MermaidBlock,
    TableBlock,
    VideoBlock,
)
from .numbering import NumberingPlan, NumberKind

__all__ = [
    "AccessibilityGate",
    "AccessibilityReport",
    "Acknowledgement",
    "Finding",
    "FindingCode",
    "FindingSeverity",
]


class FindingSeverity(StrEnum):
    """How loud a finding is. v1 never emits an error: the gate decides that."""

    SUGGESTION = "suggestion"
    WARNING = "warning"


class FindingCode(StrEnum):
    """The stable identifiers a finding carries instead of a message."""

    HEADING_LEVEL_SKIPPED = "heading_level_skipped"
    HEADING_LEVEL_ONE_IN_CONTENT = "heading_level_one_in_content"
    TABLE_NO_HEADER = "table_no_header"
    TABLE_NO_CAPTION = "table_no_caption"
    TABLE_LARGE_NO_SUMMARY = "table_large_no_summary"
    IMAGE_NO_DESCRIPTION = "image_no_description"
    MATH_NO_SPEECH = "math_no_speech"
    CHEM_NO_SPEECH = "chem_no_speech"
    DIAGRAM_NO_DESCRIPTION = "diagram_no_description"
    AUDIO_NO_TRANSCRIPT = "audio_no_transcript"
    VIDEO_NO_CAPTIONS = "video_no_captions"
    VIDEO_NO_TRANSCRIPT = "video_no_transcript"
    PDF_NO_DESCRIPTION = "pdf_no_description"


class AccessibilityGate(StrEnum):
    """What a deployment does with findings when a version is published.

    ``off`` ignores them, ``warn`` publishes and reports them, ``block``
    publishes only once every warning is acknowledged for that version. The
    setting is deployment state; the findings themselves never depend on it.
    """

    OFF = "off"
    WARN = "warn"
    BLOCK = "block"

    @classmethod
    def parse(cls, value: str) -> AccessibilityGate:
        """Read the setting, refusing anything outside the vocabulary."""
        try:
            return cls(value.strip().lower())
        except ValueError as exc:
            allowed = ", ".join(member.value for member in cls)
            raise ValueError(f"accessibility gate must be one of {allowed}") from exc


class Finding(BaseModel):
    """One block-scoped remark about the version being published."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    code: FindingCode
    block_id: BlockId
    severity: FindingSeverity
    params: dict[str, str] = Field(default_factory=dict)


class Acknowledgement(BaseModel):
    """One recorded decision to publish a version despite a warning code.

    It is append-only and lives beside the version, never inside it: the
    version stays immutable, and the acknowledgement explains why a warning
    was accepted for that exact snapshot by that actor.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    MAX_REASON_LENGTH: ClassVar[int] = 1_000

    document_id: UUID
    version_id: UUID
    code: FindingCode
    actor: str = Field(min_length=1, max_length=255)
    reason: str = Field(min_length=1, max_length=MAX_REASON_LENGTH)
    created_at: AwareDatetime

    @field_validator("reason")
    @classmethod
    def reject_blank_reason(cls, value: str) -> str:
        """An acknowledgement has to say something."""
        stripped = value.strip()
        if not stripped:
            raise ValueError("an acknowledgement needs a reason")
        return stripped


class AccessibilityReport(BaseModel):
    """Every finding of one block tree, in document order.

    ``numbering`` is the plan the rendering would use, because "the table has
    no caption" is only a defect for a table that would carry a number.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    findings: tuple[Finding, ...] = ()

    #: A version holds at most 2 000 blocks, so it cannot yield more findings.
    MAX_FINDINGS: ClassVar[int] = 2_000

    #: An alt text longer than this stops being readable in one breath, so the
    #: gate suggests a separate long description instead.
    LONG_ALT: ClassVar[int] = 125

    @classmethod
    def evaluate(
        cls,
        blocks: BlockList,
        numbering: NumberingPlan | None = None,
        *,
        limit: int = MAX_FINDINGS,
    ) -> AccessibilityReport:
        """Read one block tree and report every finding it carries."""
        plan = numbering if numbering is not None else NumberingPlan.build(blocks)
        kinds: dict[str, set[NumberKind]] = {}
        for entry in plan.entries:
            kinds.setdefault(entry.block_id, set()).add(entry.kind)
        findings: list[Finding] = []
        previous_level = 1
        for block in blocks.walk():
            if len(findings) >= limit:
                break
            carried = kinds.get(block.id, set())
            if isinstance(block, HeadingBlock):
                if block.level == 1:
                    findings.append(
                        Finding(
                            code=FindingCode.HEADING_LEVEL_ONE_IN_CONTENT,
                            block_id=block.id,
                            severity=FindingSeverity.WARNING,
                            params={"level": str(block.level)},
                        )
                    )
                if block.level > previous_level + 1:
                    findings.append(
                        Finding(
                            code=FindingCode.HEADING_LEVEL_SKIPPED,
                            block_id=block.id,
                            severity=FindingSeverity.WARNING,
                            params={"from": str(previous_level), "to": str(block.level)},
                        )
                    )
                previous_level = block.level
            elif isinstance(block, TableBlock):
                if not block.header:
                    findings.append(
                        Finding(
                            code=FindingCode.TABLE_NO_HEADER,
                            block_id=block.id,
                            severity=FindingSeverity.WARNING,
                            params={"rows": str(len(block.rows))},
                        )
                    )
                if NumberKind.TABLE in carried and block.caption is None:
                    findings.append(
                        Finding(
                            code=FindingCode.TABLE_NO_CAPTION,
                            block_id=block.id,
                            severity=FindingSeverity.WARNING,
                        )
                    )
                if cls._is_large(block) and block.speech is None:
                    findings.append(
                        Finding(
                            code=FindingCode.TABLE_LARGE_NO_SUMMARY,
                            block_id=block.id,
                            severity=FindingSeverity.WARNING,
                            params={
                                "rows": str(len(block.rows)),
                                "columns": str(block.column_count),
                            },
                        )
                    )
            elif isinstance(block, AudioBlock):
                if block.transcript is None:
                    findings.append(
                        Finding(
                            code=FindingCode.AUDIO_NO_TRANSCRIPT,
                            block_id=block.id,
                            severity=FindingSeverity.WARNING,
                        )
                    )
            elif isinstance(block, VideoBlock):
                if block.captions is None or block.captions.media_id is None:
                    findings.append(
                        Finding(
                            code=FindingCode.VIDEO_NO_CAPTIONS,
                            block_id=block.id,
                            severity=FindingSeverity.WARNING,
                        )
                    )
                if block.transcript is None:
                    findings.append(
                        Finding(
                            code=FindingCode.VIDEO_NO_TRANSCRIPT,
                            block_id=block.id,
                            severity=FindingSeverity.WARNING,
                        )
                    )
            elif isinstance(block, DocumentBlock):
                if block.description is None:
                    findings.append(
                        Finding(
                            code=FindingCode.PDF_NO_DESCRIPTION,
                            block_id=block.id,
                            severity=FindingSeverity.WARNING,
                        )
                    )
            elif isinstance(block, LatexBlock):
                if NumberKind.FORMULA in carried and block.speech is None:
                    findings.append(
                        Finding(
                            code=FindingCode.MATH_NO_SPEECH,
                            block_id=block.id,
                            severity=FindingSeverity.WARNING,
                        )
                    )
            elif isinstance(block, ChemistryBlock):
                spoken = block.speech
                if spoken is None and not (block.kind is ChemistryKind.STRUCTURE and block.alt):
                    findings.append(
                        Finding(
                            code=FindingCode.CHEM_NO_SPEECH,
                            block_id=block.id,
                            severity=FindingSeverity.WARNING,
                            params={"kind": block.kind.value},
                        )
                    )
            elif isinstance(block, MermaidBlock):
                if block.description is None and block.speech is None:
                    findings.append(
                        Finding(
                            code=FindingCode.DIAGRAM_NO_DESCRIPTION,
                            block_id=block.id,
                            severity=FindingSeverity.WARNING,
                        )
                    )
            elif isinstance(block, ImageBlock):
                if block.description is None and len(block.alt) > cls.LONG_ALT:
                    findings.append(
                        Finding(
                            code=FindingCode.IMAGE_NO_DESCRIPTION,
                            block_id=block.id,
                            severity=FindingSeverity.SUGGESTION,
                            params={"alt_length": str(len(block.alt))},
                        )
                    )
        return cls(findings=tuple(findings))

    @staticmethod
    def _is_large(table: TableBlock) -> bool:
        """Whether a table is too big to be read aloud cell by cell."""
        return table.column_count * len(table.rows) > 50

    def warnings(self) -> tuple[Finding, ...]:
        """Only the findings the gate can refuse for."""
        return tuple(
            finding for finding in self.findings if finding.severity is FindingSeverity.WARNING
        )

    def codes(self) -> frozenset[FindingCode]:
        """The distinct codes present, which is what an acknowledgement names."""
        return frozenset(finding.code for finding in self.findings)

    def unacknowledged(self, acknowledged: frozenset[FindingCode]) -> tuple[Finding, ...]:
        """The warnings still blocking a ``block`` gate."""
        return tuple(finding for finding in self.warnings() if finding.code not in acknowledged)

    def refuses(self, gate: AccessibilityGate, acknowledged: frozenset[FindingCode]) -> bool:
        """Whether ``gate`` refuses this report given what was acknowledged."""
        if gate is AccessibilityGate.OFF:
            return False
        if gate is AccessibilityGate.BLOCK:
            return bool(self.unacknowledged(acknowledged))
        return False

    def for_block(self, block_id: str) -> tuple[Finding, ...]:
        """The findings of one block, for the editor's per-block hint."""
        return tuple(finding for finding in self.findings if finding.block_id == block_id)

    def acknowledge(
        self,
        code: FindingCode,
        *,
        document_id: UUID,
        version_id: UUID,
        actor: str,
        reason: str,
        at: AwareDatetime,
    ) -> Acknowledgement:
        """Record one decision to publish despite ``code`` on this version."""
        if code not in self.codes():
            raise AccessibilityAcknowledgementError(version_id, (code.value,))
        return Acknowledgement(
            document_id=document_id,
            version_id=version_id,
            code=code,
            actor=actor,
            reason=reason,
            created_at=at,
        )
