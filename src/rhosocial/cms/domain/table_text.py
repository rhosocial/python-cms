# src/rhosocial/cms/domain/table_text.py
"""Delimited text: the authoring surface of a table block.

A table is written as delimited text -- CSV by default, with TSV and
semicolon-separated text equally accepted -- and stored as its parsed rows.
The text is the authority the rows are derived from, exactly as a prose block's
markup is the authority its inline AST is derived from: the editor shows the
text, the reading surface shows the projection.

Parsing and composing live here, as methods of one value object, so the editor
form, the controller and the renderer never grow their own delimiter logic.
"""

from __future__ import annotations

import csv
import io
from collections.abc import Sequence
from enum import StrEnum
from typing import ClassVar

from pydantic import BaseModel, ConfigDict, Field


class TableFormat(StrEnum):
    """The delimited formats a table's source can be written in."""

    CSV = "csv"
    TSV = "tsv"
    SEMICOLON = "semicolon"

    @property
    def delimiter(self) -> str:
        """The one character that separates cells in this format."""
        if self is TableFormat.TSV:
            return "\t"
        if self is TableFormat.SEMICOLON:
            return ";"
        return ","

    @property
    def label_key(self) -> str:
        """The catalogue key naming this format in the interface."""
        return f"web.blocks.table_format_{self.value}"

    @classmethod
    def parse(cls, raw: str) -> TableFormat:
        """The format a wire value names, CSV when the value is empty."""
        value = raw.strip()
        return cls.CSV if not value else cls(value)


class TableText(BaseModel):
    """One table source and the rows it describes.

    ``has_header`` decides whether the first non-blank line is the header row
    or the first data row; it is the author's choice, not a property of the
    delimiter, because CSV by itself does not distinguish the two.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: Bounded like the table payload: text that cannot become a table is
    #: rejected before it is parsed at all.
    MAX_CHARS: ClassVar[int] = 128 * 1024

    text: str = Field(default="", max_length=MAX_CHARS)
    format: TableFormat = TableFormat.CSV
    has_header: bool = False

    @property
    def is_blank(self) -> bool:
        """Whether the source carries no cells at all."""
        return not self.text.strip()

    def rows(self) -> tuple[tuple[str, ...], ...]:
        """Every non-blank line as cells, quotes and delimiters honoured."""
        reader = csv.reader(
            io.StringIO(self.text),
            delimiter=self.format.delimiter,
            quotechar='"',
        )
        return tuple(
            tuple(cell.strip() for cell in row)
            for row in reader
            if any(cell.strip() for cell in row)
        )

    def split(self) -> tuple[tuple[str, ...], tuple[tuple[str, ...], ...]]:
        """The header cells (empty when there is no header) and the data rows."""
        parsed = self.rows()
        if not parsed:
            return (), ()
        if self.has_header:
            return parsed[0], parsed[1:]
        return (), parsed

    @classmethod
    def compose(
        cls,
        header: Sequence[str],
        rows: Sequence[Sequence[str]],
        source_format: TableFormat = TableFormat.CSV,
    ) -> str:
        """The delimited text a stored table is edited as.

        Quoting is minimal and deterministic, so a table that is opened and
        saved without a change round-trips to the same text.
        """
        buffer = io.StringIO()
        writer = csv.writer(
            buffer,
            delimiter=source_format.delimiter,
            quotechar='"',
            quoting=csv.QUOTE_MINIMAL,
            lineterminator="\n",
        )
        if header:
            writer.writerow(list(header))
        for row in rows:
            writer.writerow(list(row))
        return buffer.getvalue().rstrip("\n")
