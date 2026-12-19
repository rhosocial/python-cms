# tests/test_golden_document.py
"""Golden fixture: the persisted shape of a document version must not drift."""

import json
from pathlib import Path
from typing import Any

from rhosocial.cms.domain import (
    BlockList,
    Document,
    DocumentEditor,
    DocumentVersion,
    VersionHistory,
)


class GoldenDocument:
    """Loads the frozen fixture shared by the golden tests."""

    PATH = Path(__file__).parent / "fixtures" / "golden_document.json"

    @staticmethod
    def payload() -> dict[str, Any]:
        return json.loads(GoldenDocument.PATH.read_text(encoding="utf-8"))

    @staticmethod
    def document() -> Document:
        return Document.model_validate(GoldenDocument.payload()["document"])

    @staticmethod
    def version() -> DocumentVersion:
        return DocumentVersion.model_validate(GoldenDocument.payload()["version"])


def test_golden_document_round_trips() -> None:
    payload = GoldenDocument.payload()
    assert GoldenDocument.document().model_dump(mode="json") == payload["document"]
    assert GoldenDocument.version().model_dump(mode="json") == payload["version"]


def test_golden_document_has_every_supported_type() -> None:
    blocks = GoldenDocument.version().blocks
    assert isinstance(blocks, BlockList)
    assert {block.type for block in blocks.blocks()} == {
        "paragraph",
        "heading",
        "list",
        "table",
        "quote",
        "code",
        "markdown",
        "latex",
        "mermaid",
        "image",
    }


def test_golden_document_is_a_consistent_editor_state() -> None:
    document = GoldenDocument.document()
    version = GoldenDocument.version()
    editor = DocumentEditor(
        document=document,
        history=VersionHistory(document_id=document.id, versions=(version,)),
    )
    assert editor.document.head_version_id == version.id
    assert editor.document.revision == len(editor.history)
