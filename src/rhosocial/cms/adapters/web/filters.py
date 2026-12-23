# src/rhosocial/cms/adapters/web/filters.py
"""Jinja filters the CMS templates need beyond gettext.

A filter is a callable value object: the environment holds one instance and
every template call goes through it, so the diff rules stay written once.
The word-level comparison itself lives in the domain (:class:`InlineDiff`);
this module only adapts a pair of blocks to it and marks the answer safe.
"""

from __future__ import annotations

import html
import re
from typing import ClassVar

from markupsafe import Markup

from ...domain.blocks import BaseBlock
from ...domain.inline_diff import InlineDiff

__all__ = ["HeadlineMarkup", "InlineDiffFilter"]


class InlineDiffFilter:
    """Render the word-level difference of two blocks as safe HTML.

    Inline-diff highlighting is markup this project produced, escaped per
    segment first: marking it safe here cannot let hostile block content in.
    """

    __slots__ = ()

    def __call__(self, before: BaseBlock | None, after: BaseBlock | None) -> Markup:
        """The merged diff of two blocks' plain text, or nothing when it does not apply.

        Only text-bearing blocks have a ``plain_text`` projection. A table,
        image, chemistry structure or media block is compared by its typed
        detail instead, so this filter stays silent for them; the row still
        renders both sides.
        """
        if before is None or after is None:
            return Markup("")
        if before.plain_text is None or after.plain_text is None:
            return Markup("")
        return Markup(
            InlineDiff.between(
                before.plain_text,
                after.plain_text,
            ).html()
        )


class HeadlineMarkup:
    """Render a search headline as HTML: ``<mark>`` survives, nothing else does.

    The headline is server-generated but its *content* is document text, which
    is hostile. Only the literal marker pair the snippet producer emits is
    re-emitted as markup; every character between markers is escaped, so a
    document containing ``<script>`` (or a forged marker) can never produce an
    element other than ``mark``.

    The two snippet producers disagree on escaping -- the SQL ``ts_headline``
    returns raw text, the in-memory mirror returns already-escaped text -- so
    each segment is unescaped once before it is escaped again: escaping is
    idempotent, and an entity-looking word in a raw snippet is the only case
    that loses a level of quoting, never safety.
    """

    START: ClassVar[str] = "<mark>"
    END: ClassVar[str] = "</mark>"
    MARKER: ClassVar[re.Pattern[str]] = re.compile(r"</?mark>")

    __slots__ = ()

    def __call__(self, headline: str | None) -> Markup:
        """The headline with only marker tags live, or nothing for an empty one."""
        if not headline:
            return Markup("")
        parts: list[Markup] = []
        cursor = 0
        for match in self.MARKER.finditer(headline):
            parts.append(self.escaped(headline[cursor : match.start()]))
            parts.append(Markup(match.group(0)))
            cursor = match.end()
        parts.append(self.escaped(headline[cursor:]))
        return Markup("").join(parts)

    @classmethod
    def escaped(cls, text: str) -> Markup:
        """One text segment, escaped exactly once."""
        if not text:
            return Markup("")
        return Markup(html.escape(html.unescape(text), quote=False))
