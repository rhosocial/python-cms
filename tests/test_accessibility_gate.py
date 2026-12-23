# tests/test_accessibility_gate.py
"""The publish gate: findings on the version being published, and acks.

The service is exercised over the in-memory ports, so the code path the REST
and Web actions call is the one under test: no second implementation of the
rule exists for a test to drift away from.
"""

from __future__ import annotations

import pytest
from support import Blocks, DocumentEditor, Editors, Times

from rhosocial.cms.domain import (
    AccessibilityGate,
    BlockList,
    FindingCode,
    TableBlock,
)
from rhosocial.cms.errors import (
    AccessibilityAcknowledgementError,
    AccessibilityGateError,
)
from rhosocial.cms.inputs import AcknowledgementInput, PublishInput
from rhosocial.cms.repositories import (
    InMemoryAccessibilityAckRepository,
    InMemoryDocumentRepository,
    InMemoryPublicationRepository,
)
from rhosocial.cms.services import Clock, PublicationService

TABLE_WARNINGS = frozenset({FindingCode.TABLE_NO_HEADER})


def table_blocks(block_id: str = "t1") -> BlockList:
    """A table with no header row: the table findings are fixed codes."""
    return BlockList(
        root=(
            TableBlock(
                id=block_id,
                header=(),
                rows=(("Alpha", "One"),),
            ),
        )
    )


def editor_with_table() -> DocumentEditor:
    """An editor whose only head version carries a warning."""
    editor = Editors.empty()
    result = editor.save(
        expected_revision=0,
        blocks=table_blocks(),
        title="Symbols",
        actor="author",
        at=Times.EDIT,
    )
    return DocumentEditor(document=result.document, history=result.history)


def editor_with_warning_then_clean() -> DocumentEditor:
    """Two versions: the first warns, the second does not."""
    editor = editor_with_table()
    result = editor.save(
        expected_revision=1,
        blocks=Blocks.single("Now it is prose."),
        title="Symbols",
        actor="author",
        at=Times.EDIT_2,
    )
    return DocumentEditor(document=result.document, history=result.history)


def service_for(
    editor: DocumentEditor,
    *,
    gate: AccessibilityGate,
    acks: InMemoryAccessibilityAckRepository | None = None,
) -> PublicationService:
    """The publication service over in-memory ports."""
    return PublicationService(
        InMemoryDocumentRepository(editors=[editor]),
        InMemoryPublicationRepository(),
        Clock(),
        acks=acks or InMemoryAccessibilityAckRepository(),
        gate=gate,
    )


class TestWarnGate:
    async def test_a_warning_does_not_stop_a_warn_deployment(self) -> None:
        editor = editor_with_table()
        service = service_for(editor, gate=AccessibilityGate.WARN)
        view = await service.publish(
            PublishInput(document_id=editor.document.id, version_id=editor.history.versions[0].id),
            actor="publisher",
        )
        assert view.active
        assert view.accessibility is not None
        assert view.accessibility.gate is AccessibilityGate.WARN
        codes = {finding.code for finding in view.accessibility.findings}
        assert codes == {FindingCode.TABLE_NO_HEADER, FindingCode.TABLE_NO_CAPTION}
        assert view.accessibility.acknowledged == ()

    async def test_a_clean_version_reports_no_findings(self) -> None:
        editor = Editors.with_versions(1)
        service = service_for(editor, gate=AccessibilityGate.WARN)
        view = await service.publish(
            PublishInput(document_id=editor.document.id, version_id=editor.history.versions[0].id),
            actor="publisher",
        )
        assert view.accessibility is not None
        assert view.accessibility.findings == ()


class TestBlockGate:
    async def test_unacknowledged_warnings_refuse_the_publish(self) -> None:
        editor = editor_with_table()
        service = service_for(editor, gate=AccessibilityGate.BLOCK)
        with pytest.raises(AccessibilityGateError) as raised:
            await service.publish(
                PublishInput(
                    document_id=editor.document.id,
                    version_id=editor.history.versions[0].id,
                ),
                actor="publisher",
            )
        assert raised.value.codes == ("table_no_header", "table_no_caption")
        assert raised.value.version_id == editor.history.versions[0].id
        assert await service.active(editor.document.id) is None

    async def test_every_code_acknowledged_lets_it_publish(self) -> None:
        editor = editor_with_table()
        acks = InMemoryAccessibilityAckRepository()
        service = service_for(editor, gate=AccessibilityGate.BLOCK, acks=acks)
        version_id = editor.history.versions[0].id
        view = await service.publish(
            PublishInput(
                document_id=editor.document.id,
                version_id=version_id,
                acknowledgements=(
                    AcknowledgementInput(code=FindingCode.TABLE_NO_HEADER, reason="Header implied"),
                    AcknowledgementInput(
                        code=FindingCode.TABLE_NO_CAPTION, reason="Named in prose"
                    ),
                ),
            ),
            actor="publisher",
        )
        assert view.active
        assert view.accessibility is not None
        assert set(view.accessibility.acknowledged) == {
            FindingCode.TABLE_NO_HEADER,
            FindingCode.TABLE_NO_CAPTION,
        }
        recorded = await acks.recorded(editor.document.id, version_id)
        assert {acknowledgement.code for acknowledgement in recorded} == {
            FindingCode.TABLE_NO_HEADER,
            FindingCode.TABLE_NO_CAPTION,
        }
        assert all(acknowledgement.actor == "publisher" for acknowledgement in recorded)
        assert all(acknowledgement.reason for acknowledgement in recorded)

    async def test_a_previous_acknowledgement_keeps_counting(self) -> None:
        editor = editor_with_table()
        acks = InMemoryAccessibilityAckRepository()
        service = service_for(editor, gate=AccessibilityGate.BLOCK, acks=acks)
        version_id = editor.history.versions[0].id
        await service.publish(
            PublishInput(
                document_id=editor.document.id,
                version_id=version_id,
                acknowledgements=(
                    AcknowledgementInput(code=FindingCode.TABLE_NO_HEADER, reason="Header implied"),
                    AcknowledgementInput(
                        code=FindingCode.TABLE_NO_CAPTION, reason="Named in prose"
                    ),
                ),
            ),
            actor="publisher",
        )
        repeated = await service.publish(
            PublishInput(document_id=editor.document.id, version_id=version_id),
            actor="publisher",
        )
        assert repeated.active
        assert len(await acks.recorded(editor.document.id, version_id)) == 2

    async def test_the_gate_reads_the_chosen_version_not_the_head(self) -> None:
        editor = editor_with_warning_then_clean()
        service = service_for(editor, gate=AccessibilityGate.BLOCK)
        first, second = editor.history.versions
        with pytest.raises(AccessibilityGateError):
            await service.publish(
                PublishInput(document_id=editor.document.id, version_id=first.id),
                actor="publisher",
            )
        clean = await service.publish(
            PublishInput(document_id=editor.document.id, version_id=second.id),
            actor="publisher",
        )
        assert clean.active
        assert clean.version_id == second.id
        assert clean.accessibility is not None
        assert clean.accessibility.findings == ()

    async def test_an_unknown_code_is_refused_and_records_nothing(self) -> None:
        editor = editor_with_table()
        acks = InMemoryAccessibilityAckRepository()
        service = service_for(editor, gate=AccessibilityGate.BLOCK, acks=acks)
        with pytest.raises(AccessibilityAcknowledgementError) as raised:
            await service.publish(
                PublishInput(
                    document_id=editor.document.id,
                    version_id=editor.history.versions[0].id,
                    acknowledgements=(
                        AcknowledgementInput(
                            code=FindingCode.AUDIO_NO_TRANSCRIPT,
                            reason="Not this version",
                        ),
                    ),
                ),
                actor="publisher",
            )
        assert raised.value.codes == ("audio_no_transcript",)
        assert await acks.recorded(editor.document.id, editor.history.versions[0].id) == ()


class TestOffGate:
    async def test_off_reports_but_never_refuses(self) -> None:
        editor = editor_with_table()
        service = service_for(editor, gate=AccessibilityGate.OFF)
        view = await service.publish(
            PublishInput(document_id=editor.document.id, version_id=editor.history.versions[0].id),
            actor="publisher",
        )
        assert view.active
        assert view.accessibility is not None
        assert view.accessibility.gate is AccessibilityGate.OFF
        assert view.accessibility.findings
