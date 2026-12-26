# tests/test_commands.py

"""The command bus: typed changes apply atomically against one revision."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from rhosocial.cms.domain.blocks import (
    BlockAlign,
    BlockList,
    GroupBlock,
    HeadingBlock,
    ParagraphBlock,
)
from rhosocial.cms.domain.commands import (
    Actor,
    BlockTree,
    CollaborationPolicy,
    CommandBatch,
    DocumentSession,
    InsertBlock,
    MoveBlock,
    PolicyDeniedError,
    RemoveBlock,
    ReplaceBlocks,
    RevisionConflictError,
    SetBlockContent,
    SetBlockSettings,
    UnknownBlockError,
)
from rhosocial.cms.domain.inline import InlineRules, TextNode


def paragraph(block_id: str, text: str) -> ParagraphBlock:
    return ParagraphBlock(id=block_id, content=InlineRules.content((TextNode(text=text),)))


def heading(block_id: str, text: str, level: int = 2) -> HeadingBlock:
    return HeadingBlock(
        id=block_id,
        level=level,
        content=InlineRules.content((TextNode(text=text),)),
    )


def document() -> BlockList:
    return BlockList(root=(heading("h-1", "Title"), paragraph("p-1", "First")))


def batch(base: int, key: str, *commands, actor_kind: str = "human") -> CommandBatch:
    return CommandBatch(
        base_revision=base,
        idempotency_key=key,
        actor=Actor(kind=actor_kind, principal="tester"),
        commands=commands,
    )


def test_insert_moves_the_revision_forward() -> None:
    session = DocumentSession(document(), revision=0)
    result = session.apply(batch(0, "k-1", InsertBlock(index=2, block=paragraph("p-2", "Second"))))
    assert result.revision == 1
    assert [block.id for block in session.snapshot.root] == ["h-1", "p-1", "p-2"]


def test_set_content_replaces_only_that_block() -> None:
    session = DocumentSession(document())
    session.apply(
        batch(
            0,
            "k-2",
            SetBlockContent(
                block_id="p-1", content=InlineRules.content((TextNode(text="Edited"),))
            ),
        )
    )
    blocks = {block.id: block for block in session.snapshot.root}
    assert blocks["p-1"].plain_text == "Edited"
    assert blocks["h-1"].plain_text == "Title"


def test_set_settings_patches_only_the_named_fields() -> None:
    session = DocumentSession(document())
    session.apply(
        batch(0, "k-3", SetBlockSettings(block_id="p-1", width=6.0, align=BlockAlign.CENTER))
    )
    block = {candidate.id: candidate for candidate in session.snapshot.root}["p-1"]
    assert block.width == 6.0
    assert block.align is BlockAlign.CENTER
    assert block.lang is None


def test_move_into_a_group_keeps_the_block() -> None:
    group = GroupBlock(id="g-1", layout="stack", blocks=())
    session = DocumentSession(BlockList(root=(group, paragraph("p-1", "First"))))
    session.apply(batch(0, "k-4", MoveBlock(block_id="p-1", parent_id="g-1", index=0)))
    root = session.snapshot.root
    assert len(root) == 1
    assert [child.id for child in root[0].blocks] == ["p-1"]


def test_remove_deletes_the_subtree() -> None:
    group = GroupBlock(id="g-1", layout="stack", blocks=(paragraph("p-1", "First"),))
    session = DocumentSession(BlockList(root=(group,)))
    session.apply(batch(0, "k-5", RemoveBlock(block_id="g-1")))
    assert session.snapshot.root == ()


def test_stale_base_is_refused() -> None:
    session = DocumentSession(document(), revision=4)
    with pytest.raises(RevisionConflictError) as caught:
        session.apply(batch(3, "k-6", RemoveBlock(block_id="p-1")))
    assert caught.value.base_revision == 3
    assert caught.value.revision == 4
    assert len(session.snapshot.root) == 2


def test_a_retried_batch_is_a_no_op() -> None:
    session = DocumentSession(document())
    first = session.apply(batch(0, "k-7", RemoveBlock(block_id="p-1")))
    second = session.apply(batch(0, "k-7", RemoveBlock(block_id="p-1")))
    assert second.deduplicated is True
    assert second.revision == first.revision == 1


def test_a_failed_batch_leaves_the_document_untouched() -> None:
    session = DocumentSession(document())
    with pytest.raises(UnknownBlockError):
        session.apply(
            batch(
                0,
                "k-8",
                RemoveBlock(block_id="p-1"),
                RemoveBlock(block_id="missing"),
            )
        )
    assert session.revision == 0
    assert [block.id for block in session.snapshot.root] == ["h-1", "p-1"]


def test_duplicate_ids_are_rejected_by_the_tree() -> None:
    session = DocumentSession(document())
    with pytest.raises(ValidationError):
        session.apply(batch(0, "k-9", InsertBlock(index=0, block=paragraph("p-1", "Clash"))))
    assert session.revision == 0


def test_policy_limits_agent_batches() -> None:
    policy = CollaborationPolicy(agent_max_commands=1)
    session = DocumentSession(document())
    with pytest.raises(PolicyDeniedError):
        session.apply(
            batch(
                0,
                "k-10",
                RemoveBlock(block_id="p-1"),
                RemoveBlock(block_id="h-1"),
                actor_kind="agent",
            ),
            policy,
        )
    assert session.revision == 0


def test_a_tree_find_reaches_children() -> None:
    group = GroupBlock(id="g-1", layout="stack", blocks=(paragraph("p-1", "First"),))
    tree = BlockTree(BlockList(root=(group,)))
    assert tree.find("p-1") is not None
    assert tree.find("missing") is None


def test_replace_blocks_swaps_the_whole_forest() -> None:
    session = DocumentSession(document())
    session.apply(
        batch(0, "k-11", ReplaceBlocks(blocks=BlockList(root=(paragraph("p-9", "Only"),))))
    )
    assert [block.id for block in session.snapshot.root] == ["p-9"]
    assert session.revision == 1


def test_an_agent_may_not_replace_the_whole_forest() -> None:
    session = DocumentSession(document())
    with pytest.raises(PolicyDeniedError):
        session.apply(
            batch(
                0,
                "k-12",
                ReplaceBlocks(blocks=BlockList(root=(paragraph("p-9", "Only"),))),
                actor_kind="agent",
            ),
            CollaborationPolicy(),
        )
    assert session.revision == 0
