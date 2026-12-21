# src/rhosocial/cms/site/xml.py
"""Deterministic, injection-safe XML text rendering.

Article titles, summaries, tags and rendered HTML are hostile input (project
hard rule 5): they may contain markup, quotes or characters XML 1.0 forbids
outright. Every value that reaches an XML document goes through
:class:`XmlText`, which removes forbidden characters and escapes the rest.
"""

from __future__ import annotations

import re
from typing import ClassVar


class XmlText:
    """Escaping for XML text nodes and attribute values.

    Characters outside the XML 1.0 repertoire (most C0 controls, lone
    surrogates and the two non-characters U+FFFE/U+FFFF) are dropped rather
    than escaped: there is no XML representation for them.
    """

    FORBIDDEN: ClassVar[re.Pattern[str]] = re.compile(
        "[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]"
    )

    @staticmethod
    def clean(value: str) -> str:
        """Normalise newlines and drop characters XML cannot represent."""
        normalised = value.replace("\r\n", "\n").replace("\r", "\n")
        return XmlText.FORBIDDEN.sub("", normalised)

    @classmethod
    def text(cls, value: str) -> str:
        """Escape ``value`` for an XML text node."""
        return cls.clean(value).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")

    @classmethod
    def attribute(cls, value: str) -> str:
        """Escape ``value`` and wrap it in double quotes for an attribute."""
        escaped = cls.text(value).replace('"', "&quot;")
        return f'"{escaped}"'
