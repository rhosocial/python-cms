# tests/test_table_source.py
"""A table is authored as delimited text and stored as the rows it describes."""

from __future__ import annotations

import pytest

from rhosocial.cms.adapters.web.forms import BlockRow
from rhosocial.cms.controllers.web import BlockEditor
from rhosocial.cms.domain.blocks import TableBlock
from rhosocial.cms.domain.table_text import TableFormat, TableText


class TestTableText:
    """The value object owns both directions of the delimiter contract."""

    def test_compose_writes_one_line_per_row(self) -> None:
        text = TableText.compose(("Name", "Role"), (("Ada", "Author"), ("Grace", "Reviewer")))

        assert text == "Name,Role\nAda,Author\nGrace,Reviewer"

    def test_parse_reads_the_header_and_the_body(self) -> None:
        text = TableText(text="Name,Roles\nAda,Author", has_header=True)

        header, rows = text.split()

        assert header == ("Name", "Roles")
        assert rows == (("Ada", "Author"),)

    def test_without_a_header_every_line_is_a_data_row(self) -> None:
        text = TableText(text="Ada,Author\nGrace,Reviewer", has_header=False)

        header, rows = text.split()

        assert header == ()
        assert rows == (("Ada", "Author"), ("Grace", "Reviewer"))

    def test_a_quoted_cell_keeps_its_delimiter_and_quotes(self) -> None:
        text = TableText(text='Name,Note\nAda,"Author, editor"\nGrace,"said ""hi"""')

        rows = text.rows()

        assert rows == (("Name", "Note"), ("Ada", "Author, editor"), ("Grace", 'said "hi"'))

    def test_tsv_and_semicolon_are_delimiters_too(self) -> None:
        tsv = TableText(text="Name\tRole\nAda\tAuthor", format=TableFormat.TSV)
        semicolon = TableText(text="Name;Role\nAda;Author", format=TableFormat.SEMICOLON)

        assert tsv.rows() == (("Name", "Role"), ("Ada", "Author"))
        assert semicolon.rows() == (("Name", "Role"), ("Ada", "Author"))

    def test_blank_lines_are_not_rows(self) -> None:
        text = TableText(text="Name,Roles\n\nAda,Author\n")

        assert text.rows() == (("Name", "Roles"), ("Ada", "Author"))

    @pytest.mark.parametrize("source_format", list(TableFormat))
    def test_a_format_switch_keeps_the_same_cells(self, source_format: TableFormat) -> None:
        cells = (("Name", "Role"), ("Ada", "Author, editor"))
        text = TableText.compose(cells[0], cells[1:], source_format)

        assert TableText(text=text, format=source_format).rows() == cells

    def test_an_empty_source_has_no_rows(self) -> None:
        text = TableText(text=" \n ")

        assert text.is_blank
        assert text.split() == ((), ())


class TestTableBlockFromSource:
    """The editor's row becomes a table whose rows came from its source."""

    def test_a_csv_source_with_a_header_builds_a_table(self) -> None:
        row = BlockRow(
            id="t1",
            type="table",
            table_source="Name,Role\nAda,Author\nGrace,Reviewer",
            table_has_header=True,
        )

        block = BlockEditor.build(row)

        assert isinstance(block, TableBlock)
        assert block.header == ("Name", "Role")
        assert block.rows == (("Ada", "Author"), ("Grace", "Reviewer"))
        assert block.source_format is TableFormat.CSV

    def test_the_chosen_format_is_remembered(self) -> None:
        row = BlockRow(
            id="t2",
            type="table",
            table_source="Name\tRole\nAda\tAuthor",
            table_format=TableFormat.TSV,
            table_has_header=True,
        )

        block = BlockEditor.build(row)

        assert isinstance(block, TableBlock)
        assert block.rows == (("Ada", "Author"),)
        assert block.source_format is TableFormat.TSV
