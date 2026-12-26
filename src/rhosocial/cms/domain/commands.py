# src/rhosocial/cms/domain/commands.py

"""Typed document commands and the session that applies them.

Every content change in the CMS is one of the commands declared here, and
``DocumentSession.apply`` is the only place where a document's blocks move
from one revision to the next. Three callers share that path -- the editor,
the copilot, and import/export tooling -- so a change made by an agent is
auditable and replayable in exactly the same terms as one made by a person.

The commands are data: a batch carries a base revision, an idempotency key and
an actor, and is applied atomically. A batch computed against a stale revision
is refused instead of merged, because a merge the client cannot explain is a
merge the author cannot trust.
"""

from __future__ import annotations

from typing import Annotated, ClassVar, Literal

from pydantic import BaseModel, ConfigDict, Field

from .block_style import BlockStyle
from .blocks import (
    Block,
    BlockAlign,
    BlockId,
    BlockList,
    BlockName,
    BlockWidth,
    GroupBlock,
    LanguageTag,
    TextBlock,
)
from .inline import BlockContent


class CommandError(Exception):
    """The base of every refusal a command batch can receive."""


class UnknownBlockError(CommandError):
    """A command named a block that is not in this document."""

    def __init__(self, block_id: BlockId) -> None:
        super().__init__(f"unknown block: {block_id}")
        self.block_id = block_id


class UnsupportedCommandError(CommandError):
    """A command does not apply to the kind of block it named."""

    def __init__(self, block_id: BlockId, detail: str) -> None:
        super().__init__(f"{block_id}: {detail}")
        self.block_id = block_id


class RevisionConflictError(CommandError):
    """The batch was built against a revision this session no longer has."""

    def __init__(self, base_revision: int, revision: int) -> None:
        super().__init__(f"batch base {base_revision} != session {revision}")
        self.base_revision = base_revision
        self.revision = revision


class PolicyDeniedError(CommandError):
    """An actor is not allowed to submit this batch."""

    def __init__(self, detail: str) -> None:
        super().__init__(detail)


class Actor(BaseModel):
    """Who submitted a batch; the audit trail and the policy key both read it."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    kind: Literal["human", "agent", "system"] = "human"
    principal: str = Field(min_length=1, max_length=200)


class InsertBlock(BaseModel):
    """Place a block at a top-level index."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    kind: Literal["insert_block"] = "insert_block"
    index: int = Field(ge=0)
    block: Block


class RemoveBlock(BaseModel):
    """Delete a block (and, for a container, its subtree)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    kind: Literal["remove_block"] = "remove_block"
    block_id: BlockId


class MoveBlock(BaseModel):
    """Move a block to a new parent and index."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    kind: Literal["move_block"] = "move_block"
    block_id: BlockId
    parent_id: BlockId | None = None
    index: int = Field(ge=0)


class SetBlockContent(BaseModel):
    """Replace a text block's stored inline AST."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    kind: Literal["set_block_content"] = "set_block_content"
    block_id: BlockId
    content: BlockContent


class ReplaceBlocks(BaseModel):
    """Replace the whole block forest (form fallback, import, repair).

    This is the one coarse command: the form path already sends the whole
    document, so it is expressed as one command instead of a fake per-block
    diff. Only a human or system actor may use it -- an agent rewrites blocks
    one at a time so its changes stay attributable and reversible.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    kind: Literal["replace_blocks"] = "replace_blocks"
    blocks: BlockList


class SetBlockSettings(BaseModel):
    """Patch presentation hints; an omitted field keeps its current value."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    kind: Literal["set_block_settings"] = "set_block_settings"
    block_id: BlockId
    name: BlockName | None = None
    width: BlockWidth | None = None
    align: BlockAlign | None = None
    lang: LanguageTag | None = None
    style: BlockStyle | None = None

    def patch(self) -> dict[str, object]:
        """The fields this command actually changes."""
        values = {
            "name": self.name,
            "width": self.width,
            "align": self.align,
            "lang": self.lang,
            "style": self.style,
        }
        return {key: value for key, value in values.items() if value is not None}


type EditorCommand = Annotated[
    InsertBlock
    | RemoveBlock
    | MoveBlock
    | SetBlockContent
    | SetBlockSettings
    | ReplaceBlocks
    | SetDocumentMeta,
    Field(discriminator="kind"),
]


class SetDocumentMeta(BaseModel):
    """Change the document's own fields; omitted values keep their setting."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    kind: Literal["set_document_meta"] = "set_document_meta"
    title: str | None = None
    summary: str | None = None


class CommandBatch(BaseModel):
    """One atomic change set, with the revision it was computed against."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    MAX_COMMANDS: ClassVar[int] = 200

    base_revision: int = Field(ge=0)
    idempotency_key: str = Field(min_length=1, max_length=64)
    actor: Actor
    commands: tuple[EditorCommand, ...] = Field(min_length=1)


class CommandResult(BaseModel):
    """What the session did with a batch."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    revision: int
    applied: tuple[str, ...]
    deduplicated: bool = False


class CollaborationPolicy(BaseModel):
    """Limits on what an automated actor may submit in one batch."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    agent_max_commands: int = 40
    agent_max_blocks_touched: int = 40

    def check(self, batch: CommandBatch) -> None:
        if batch.actor.kind != "agent":
            return
        if len(batch.commands) > self.agent_max_commands:
            raise PolicyDeniedError(
                f"agent batch carries {len(batch.commands)} commands, "
                f"limit is {self.agent_max_commands}"
            )
        if any(isinstance(command, ReplaceBlocks) for command in batch.commands):
            raise PolicyDeniedError("an agent may not replace the whole block forest")
        touched = {
            command.block_id
            for command in batch.commands
            if getattr(command, "block_id", None) is not None
        }
        if len(touched) > self.agent_max_blocks_touched:
            raise PolicyDeniedError(
                f"agent batch touches {len(touched)} blocks, "
                f"limit is {self.agent_max_blocks_touched}"
            )


class BlockTree:
    """Immutable tree operations over the top-level blocks of one document.

    Blocks are frozen models, so every operation returns a new tree and a
    failed batch never leaves a half-applied document behind: the session
    builds the whole result before it adopts it.
    """

    def __init__(self, blocks: BlockList) -> None:
        self._root: tuple[Block, ...] = blocks.root

    @property
    def blocks(self) -> BlockList:
        """The current tree as a validated :class:`BlockList`."""
        return BlockList(root=self._root)

    def find(self, block_id: BlockId) -> Block | None:
        for block in self._root:
            found = self._find(block, block_id)
            if found is not None:
                return found
        return None

    def insert(self, index: int, block: Block) -> BlockTree:
        root = list(self._root)
        position = min(max(index, 0), len(root))
        root.insert(position, block)
        return BlockTree(BlockList(root=tuple(root)))

    def remove(self, block_id: BlockId) -> BlockTree:
        found = self.find(block_id)
        if found is None:
            raise UnknownBlockError(block_id)
        return BlockTree(BlockList(root=self._remove(self._root, block_id)))

    def move(self, block_id: BlockId, parent_id: BlockId | None, index: int) -> BlockTree:
        found = self.find(block_id)
        if found is None:
            raise UnknownBlockError(block_id)
        if parent_id is not None and not isinstance(self.find(parent_id), GroupBlock):
            raise UnknownBlockError(parent_id)
        detached = self._remove(self._root, block_id)
        return BlockTree(BlockList(root=self._attach(detached, parent_id, index, found)))

    def replace(self, block: Block) -> BlockTree:
        if self.find(block.id) is None:
            raise UnknownBlockError(block.id)
        return BlockTree(BlockList(root=self._replace(self._root, block)))

    def _find(self, block: Block, block_id: BlockId) -> Block | None:
        if block.id == block_id:
            return block
        if isinstance(block, GroupBlock):
            for child in block.blocks:
                found = self._find(child, block_id)
                if found is not None:
                    return found
        return None

    def _remove(self, blocks: tuple[Block, ...], block_id: BlockId) -> tuple[Block, ...]:
        kept: list[Block] = []
        for block in blocks:
            if block.id == block_id:
                continue
            if isinstance(block, GroupBlock):
                children = self._remove(block.blocks, block_id)
                if len(children) != len(block.blocks):
                    block = block.model_copy(update={"blocks": children})
            kept.append(block)
        return tuple(kept)

    def _replace(self, blocks: tuple[Block, ...], replacement: Block) -> tuple[Block, ...]:
        updated: list[Block] = []
        for block in blocks:
            if block.id == replacement.id:
                updated.append(replacement)
                continue
            if isinstance(block, GroupBlock):
                children = self._replace(block.blocks, replacement)
                if children != block.blocks:
                    block = block.model_copy(update={"blocks": children})
            updated.append(block)
        return tuple(updated)

    def _attach(
        self,
        blocks: tuple[Block, ...],
        parent_id: BlockId | None,
        index: int,
        block: Block,
    ) -> tuple[Block, ...]:
        if parent_id is None:
            root = list(blocks)
            root.insert(min(index, len(root)), block)
            return tuple(root)
        updated: list[Block] = []
        for candidate in blocks:
            if isinstance(candidate, GroupBlock):
                if candidate.id == parent_id:
                    children = list(candidate.blocks)
                    children.insert(min(index, len(children)), block)
                    candidate = candidate.model_copy(update={"blocks": tuple(children)})
                else:
                    candidate = candidate.model_copy(
                        update={"blocks": self._attach(candidate.blocks, parent_id, index, block)}
                    )
            updated.append(candidate)
        return tuple(updated)


class DocumentSession:
    """The working copy of one document and the revision applying commands.

    The session is per document and per writer; it holds the current tree and
    the last revision it handed out. Idempotency keys make a retried autosave
    a no-op instead of a second edit.
    """

    def __init__(
        self,
        blocks: BlockList,
        revision: int = 0,
        *,
        title: str | None = None,
        summary: str | None = None,
    ) -> None:
        self._tree = BlockTree(blocks)
        self._revision = revision
        self._title = title
        self._summary = summary
        self._results: dict[str, CommandResult] = {}

    @property
    def revision(self) -> int:
        return self._revision

    @property
    def snapshot(self) -> BlockList:
        return self._tree.blocks

    @property
    def title(self) -> str | None:
        return self._title

    @property
    def summary(self) -> str | None:
        return self._summary

    def apply(
        self, batch: CommandBatch, policy: CollaborationPolicy | None = None
    ) -> CommandResult:
        remembered = self._results.get(batch.idempotency_key)
        if remembered is not None:
            return remembered.model_copy(update={"deduplicated": True})
        if batch.base_revision != self._revision:
            raise RevisionConflictError(batch.base_revision, self._revision)
        if policy is not None:
            policy.check(batch)

        tree = self._tree
        title = self._title
        summary = self._summary
        applied: list[str] = []
        for command in batch.commands:
            if isinstance(command, SetDocumentMeta):
                title = command.title if command.title is not None else title
                summary = command.summary if command.summary is not None else summary
                applied.append(command.kind)
                continue
            tree = self._apply_one(tree, command)
            applied.append(command.kind)

        self._tree = tree
        self._title = title
        self._summary = summary
        self._revision += 1
        result = CommandResult(revision=self._revision, applied=tuple(applied))
        self._results[batch.idempotency_key] = result
        return result

    def _apply_one(self, tree: BlockTree, command: EditorCommand) -> BlockTree:
        if isinstance(command, InsertBlock):
            return tree.insert(command.index, command.block)
        if isinstance(command, RemoveBlock):
            return tree.remove(command.block_id)
        if isinstance(command, MoveBlock):
            return tree.move(command.block_id, command.parent_id, command.index)
        if isinstance(command, SetBlockContent):
            block = tree.find(command.block_id)
            if block is None:
                raise UnknownBlockError(command.block_id)
            if not isinstance(block, TextBlock):
                raise UnsupportedCommandError(command.block_id, "not a text block")
            return tree.replace(block.model_copy(update={"content": command.content}))
        if isinstance(command, ReplaceBlocks):
            return BlockTree(command.blocks)
        if isinstance(command, SetBlockSettings):
            block = tree.find(command.block_id)
            if block is None:
                raise UnknownBlockError(command.block_id)
            patch = command.patch()
            if not patch:
                return tree
            return tree.replace(block.model_copy(update=patch))
        raise UnsupportedCommandError(getattr(command, "block_id", ""), "unknown command")
