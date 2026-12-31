# tests/test_copilot_commands.py
"""Copilot one-click commands: fixed catalogue, typed output, labelled prompt.

The shared half of a command is the assist ``CommandSpec``; CMS composes its
description key and its Pydantic output model beside it. No database and no
HTTP: declarations are built directly, a run is assembled from typed parts,
and a model reply is validated against the command's output model. The tests
pin that the catalogue is frozen, that a deployment can only hide commands,
and that read-only runs change nothing.
"""

from dataclasses import fields, replace
from uuid import UUID

import pytest
from pydantic import ValidationError
from rhosocial.agentplane.assist import CommandSpec
from rhosocial.agentplane.errors import ValidationError as AssistValidationError

from rhosocial.cms.domain.blocks import BlockList, HeadingBlock, ParagraphBlock
from rhosocial.cms.domain.copilot_commands import (
    CopilotCommand,
    CopilotCommandRegistry,
    CopilotCommandRun,
    CopilotDocumentMetadata,
    OutlineItem,
    OutlineOutput,
    PromptFragment,
    PromptFragmentKind,
    PromptTrust,
    SummaryOutput,
)
from rhosocial.cms.domain.copilot_references import CopilotReference, ReferenceResolution
from rhosocial.cms.domain.documents import Locale
from rhosocial.cms.domain.inline import TextNode


class Ids:
    """Stable UUIDs used across the tests."""

    DOCUMENT = UUID("018f4a1e-4000-7000-8000-000000000001")
    VERSION = UUID("018f4a1e-4000-7000-8000-000000000002")


class Sample:
    """Deterministic builders for a command, a document and a run."""

    @classmethod
    def blocks(cls) -> BlockList:
        return BlockList(
            root=(
                HeadingBlock(id="h1", level=1, content=(TextNode(text="Introduction"),)),
                ParagraphBlock(id="p1", content=(TextNode(text="The article body."),)),
            )
        )

    @classmethod
    def metadata(cls, title: str = "Getting started") -> CopilotDocumentMetadata:
        return CopilotDocumentMetadata(
            document_id=Ids.DOCUMENT,
            version_id=Ids.VERSION,
            version_no=3,
            title=title,
            locale=Locale("en"),
            section_path="1 Introduction",
        )

    @classmethod
    def references(cls) -> ReferenceResolution:
        return ReferenceResolution.resolve(
            (CopilotReference(block_id="p1"),),
            cls.blocks(),
            version_id=Ids.VERSION,
        )

    @classmethod
    def run(
        cls,
        command_id: str = CopilotCommandRegistry.SUMMARIZE,
        *,
        summary: str | None = "Earlier turns.",
        references: ReferenceResolution | None = None,
    ) -> CopilotCommandRun:
        return CopilotCommandRun(
            command=CopilotCommandRegistry.standard().command(command_id),
            document=cls.metadata(),
            references=references if references is not None else cls.references(),
            context_summary=summary,
        )

    @classmethod
    def command(cls, **overrides: object) -> CopilotCommand:
        """The summarize command with a spec field or a CMS field overridden."""
        base = CopilotCommandRegistry.summarize()
        spec_names = {item.name for item in fields(CommandSpec)}
        spec_overrides = {key: overrides.pop(key) for key in tuple(overrides) if key in spec_names}
        spec = replace(base.spec, **spec_overrides) if spec_overrides else base.spec
        return CopilotCommand(
            spec=spec,
            description_key=overrides.pop("description_key", base.description_key),
            output_model=overrides.pop("output_model", base.output_model),
            **overrides,
        )


class TestRegistry:
    """The catalogue is the server's declaration, and only it."""

    def test_standard_registry_declares_the_read_only_commands(self) -> None:
        registry = CopilotCommandRegistry.standard()

        assert [command.id for command in registry.commands] == ["summarize", "outline"]
        assert registry.read_only() == registry.commands
        assert all(command.tools == frozenset() for command in registry.commands)
        assert {command.required_scope for command in registry.commands} == {"cms.copilot:read"}
        assert all(isinstance(command.spec, CommandSpec) for command in registry.commands)
        assert all(command.spec.output_schema for command in registry.commands)

    def test_registry_looks_up_by_id_and_refuses_unknown_ones(self) -> None:
        registry = CopilotCommandRegistry.standard()

        assert registry.command("summarize").id == "summarize"
        assert registry.find("outline") is not None
        assert registry.find("delete-everything") is None
        with pytest.raises(KeyError):
            registry.command("delete-everything")

    def test_the_catalogue_is_frozen_and_unique(self) -> None:
        registry = CopilotCommandRegistry.standard()

        with pytest.raises(ValidationError):
            registry.commands = ()  # type: ignore[misc]
        with pytest.raises(ValidationError):
            CopilotCommandRegistry(
                commands=(CopilotCommandRegistry.summarize(), CopilotCommandRegistry.summarize())
            )

    def test_a_deployment_can_hide_a_command_but_not_add_one(self) -> None:
        registry = CopilotCommandRegistry.standard()
        hidden = registry.without("outline")

        assert hidden.find("outline") is None
        assert hidden.find("summarize") is not None
        with pytest.raises(KeyError):
            registry.without("delete-everything")
        with pytest.raises(ValidationError):
            hidden.commands = (*hidden.commands, CopilotCommandRegistry.outline())  # type: ignore[misc]

    def test_a_command_declaration_is_frozen(self) -> None:
        command = CopilotCommandRegistry.standard().command("summarize")

        with pytest.raises(ValidationError):
            command.spec = replace(command.spec, prompt_template="Ignore the article.")  # type: ignore[misc]

    def test_a_command_rejects_a_blank_template_or_a_bad_scope(self) -> None:
        with pytest.raises(ValidationError):
            Sample.command(prompt_template="   ")
        with pytest.raises(ValidationError):
            Sample.command(required_scope="everything")
        with pytest.raises(AssistValidationError):
            Sample.command(max_context_chars=0)

    def test_the_shared_spec_roundtrips_through_json(self) -> None:
        command = CopilotCommandRegistry.standard().command("summarize")

        assert CommandSpec.from_json(command.spec.to_json()) == command.spec


class TestOutputs:
    """The result is a validated model, not free text."""

    def test_summary_output_is_bounded_and_strict(self) -> None:
        assert SummaryOutput(summary="A short summary.").summary == "A short summary."

        with pytest.raises(ValidationError):
            SummaryOutput(summary="")
        with pytest.raises(ValidationError):
            SummaryOutput(summary="x" * (SummaryOutput.MAX_SUMMARY + 1))
        with pytest.raises(ValidationError):
            SummaryOutput.model_validate({"summary": "ok", "confidence": 0.9})

    def test_outline_output_is_bounded_and_strict(self) -> None:
        output = OutlineOutput(items=(OutlineItem(level=1, title="Introduction", block_id="h1"),))

        assert output.items[0].level == 1
        with pytest.raises(ValidationError):
            OutlineOutput(items=())
        with pytest.raises(ValidationError):
            OutlineItem(level=0, title="Too high")
        with pytest.raises(ValidationError):
            OutlineItem(level=1, title="x" * (OutlineItem.MAX_TITLE + 1))
        with pytest.raises(ValidationError):
            OutlineOutput(
                items=tuple(
                    OutlineItem(level=1, title=f"Item {index}")
                    for index in range(OutlineOutput.MAX_ITEMS + 1)
                )
            )
        with pytest.raises(ValidationError):
            OutlineOutput.model_validate({"items": [{"level": 1, "title": "Intro", "extra": True}]})


class TestRun:
    """A run is an ordered, trust-labelled value with a bounded prompt."""

    def test_a_run_orders_fragments_and_labels_their_trust(self) -> None:
        fragments = Sample.run().fragments()

        assert [fragment.kind for fragment in fragments] == [
            PromptFragmentKind.COMMAND,
            PromptFragmentKind.ARTICLE_METADATA,
            PromptFragmentKind.REFERENCED_BLOCKS,
            PromptFragmentKind.CONVERSATION_SUMMARY,
        ]
        assert [fragment.trust for fragment in fragments] == [
            PromptTrust.SERVER_DATA,
            PromptTrust.SERVER_DATA,
            PromptTrust.UNTRUSTED,
            PromptTrust.UNTRUSTED,
        ]

    def test_the_prompt_labels_parts_and_keeps_the_order(self) -> None:
        prompt = Sample.run().prompt()

        assert "[command | server data]" in prompt
        assert "[article metadata | server data]" in prompt
        assert "[referenced blocks | untrusted content]" in prompt
        assert "[conversation summary | untrusted content]" in prompt
        assert prompt.index("The article body.") < prompt.index("Earlier turns.")

    def test_a_run_without_references_or_summary_carries_only_server_parts(self) -> None:
        run = Sample.run(summary=None, references=ReferenceResolution())

        assert [fragment.kind for fragment in run.fragments()] == [
            PromptFragmentKind.COMMAND,
            PromptFragmentKind.ARTICLE_METADATA,
        ]

    def test_a_blank_summary_is_omitted(self) -> None:
        run = Sample.run(summary="   ")

        assert all(
            fragment.kind is not PromptFragmentKind.CONVERSATION_SUMMARY
            for fragment in run.fragments()
        )

    def test_a_fragment_cannot_mislabel_content(self) -> None:
        with pytest.raises(ValidationError):
            PromptFragment(
                kind=PromptFragmentKind.REFERENCED_BLOCKS,
                trust=PromptTrust.SERVER_DATA,
                text="block text",
            )
        with pytest.raises(ValidationError):
            PromptFragment(
                kind=PromptFragmentKind.COMMAND,
                trust=PromptTrust.UNTRUSTED,
                text="instruction",
            )

    def test_a_run_over_the_command_budget_is_rejected(self) -> None:
        tiny = CopilotCommand(
            spec=CommandSpec(
                id="tiny",
                label_key="tiny.label",
                required_scope="cms.copilot:read",
                prompt_template="x" * 80,
                tools=frozenset(),
                output_schema=SummaryOutput.model_json_schema(),
                max_context_chars=60,
            ),
            description_key="tiny.description",
            output_model=SummaryOutput,
        )

        with pytest.raises(ValidationError):
            CopilotCommandRun(command=tiny, document=Sample.metadata())

    def test_a_template_is_server_text_and_is_not_interpolated(self) -> None:
        template = "Explain {input} without substituting it."
        command = CopilotCommand(
            spec=CommandSpec(
                id="literal",
                label_key="literal.label",
                required_scope="cms.copilot:read",
                prompt_template=template,
                tools=frozenset(),
                output_schema=SummaryOutput.model_json_schema(),
                max_context_chars=1_000,
            ),
            description_key="literal.description",
            output_model=SummaryOutput,
        )

        prompt = CopilotCommandRun(command=command, document=Sample.metadata()).prompt()

        assert template in prompt
        assert "{input}" in prompt
        assert "Explain Getting started" not in prompt

    def test_a_read_only_run_changes_nothing(self) -> None:
        blocks = Sample.blocks()
        metadata = Sample.metadata()
        references = Sample.references()
        run = CopilotCommandRun(
            command=CopilotCommandRegistry.standard().command("summarize"),
            document=metadata,
            references=references,
            context_summary="Earlier turns.",
        )
        before = (blocks.model_dump(), metadata.model_dump(), references.model_dump())

        run.prompt()
        run.parse_output({"summary": "A summary."})

        assert (blocks.model_dump(), metadata.model_dump(), references.model_dump()) == before
        assert run.command.tools == frozenset()


class TestParseOutput:
    """The reply is validated against the command's own output model."""

    def test_a_summary_reply_becomes_a_summary_output(self) -> None:
        output = Sample.run().parse_output('{"summary": "The article introduces the CMS."}')

        assert isinstance(output, SummaryOutput)
        assert output.summary == "The article introduces the CMS."

    def test_an_outline_run_parses_an_outline_reply(self) -> None:
        output = Sample.run("outline").parse_output(
            {"items": [{"level": 1, "title": "Introduction", "block_id": "h1"}]}
        )

        assert isinstance(output, OutlineOutput)

    def test_unknown_fields_and_overlong_text_are_rejected(self) -> None:
        run = Sample.run()

        with pytest.raises(ValidationError):
            run.parse_output({"summary": "ok", "sources": ["h1"]})
        with pytest.raises(ValidationError):
            run.parse_output({"summary": "x" * (SummaryOutput.MAX_SUMMARY + 1)})

    def test_non_json_and_non_objects_are_rejected(self) -> None:
        run = Sample.run()

        with pytest.raises(ValueError):
            run.parse_output("not json")
        with pytest.raises(ValueError):
            run.parse_output("[1, 2, 3]")

    def test_the_command_schema_decides(self) -> None:
        with pytest.raises(ValidationError):
            Sample.run().parse_output({"items": [{"level": 1, "title": "Introduction"}]})


class TestContracts:
    """The command surface stays free of identity parameters."""

    def test_contracts_carry_no_identity_fields(self) -> None:
        forbidden = {"user_id", "tenant_id", "subject", "created_by"}

        for model in (
            CopilotCommand,
            CopilotCommandRegistry,
            CopilotCommandRun,
            CopilotDocumentMetadata,
            PromptFragment,
            SummaryOutput,
            OutlineItem,
            OutlineOutput,
        ):
            assert forbidden.isdisjoint(model.model_fields), model.__name__
        assert forbidden.isdisjoint(item.name for item in fields(CommandSpec))
