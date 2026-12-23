# src/rhosocial/cms/domain/naming.py
"""One alphabet for every human-readable name in the CMS.

Block names, anchor names and the names references point at are the same kind
of value: a path-safe slug that keeps the authored case, compares
case-insensitively and never shadows a version selector. Keeping the rules in
one class means a name valid in one place is valid in the others, and every
uniqueness check anywhere compares the same folded key.

Reserved words are matched case-insensitively because ``head``/``HEAD`` and
``published``/``Published`` are the same selector token; the name itself keeps
the case the author wrote (``Arch-Overview`` stays as written).
"""

from __future__ import annotations

import unicodedata
from typing import Annotated, Any, ClassVar

from pydantic import AfterValidator

__all__ = ["Name", "NameRules"]


class NameRules:
    """The alphabet and bounds of a human-readable name.

    A name is NFC-normalised and drawn from Unicode letters and digits plus
    ``-`` and ``_`` -- path-safe by construction, so it can never be confused
    with URI structure. It must contain at least one letter or digit (``-``
    alone is not a name), must not be purely numeric (it would read like a
    generated section number) and must not be one of the reserved
    version-selector words, whatever its case.
    """

    MAX_LENGTH: ClassVar[int] = 80
    RESERVED: ClassVar[frozenset[str]] = frozenset({"head", "published", "draft", "latest"})
    EXTRA: ClassVar[frozenset[str]] = frozenset({"-", "_"})

    @classmethod
    def normalize(cls, value: Any) -> str:
        """NFC-normalise ``value`` and reject characters outside the alphabet."""
        if not isinstance(value, str):
            raise ValueError(f"a name must be a string, not {type(value).__name__}")
        normalized = unicodedata.normalize("NFC", value)
        if not normalized:
            raise ValueError("a name must not be empty")
        for character in normalized:
            if character.isalnum() or character in cls.EXTRA:
                continue
            raise ValueError(
                f"name {value!r} contains {character!r}; "
                "only Unicode letters, digits, '-' and '_' are allowed"
            )
        return normalized

    @classmethod
    def validate(cls, value: Any) -> str:
        """Apply every name rule: alphabet, length, shape and reserved words."""
        normalized = cls.normalize(value)
        if len(normalized) > cls.MAX_LENGTH:
            raise ValueError(f"a name holds at most {cls.MAX_LENGTH} characters")
        if not any(character.isalnum() for character in normalized):
            raise ValueError("a name needs at least one letter or digit")
        if normalized.isdigit():
            raise ValueError("a pure-numeric name would read like a section number")
        return cls.reject_reserved(normalized)

    @classmethod
    def uniqueness_key(cls, value: str) -> str:
        """The key a uniqueness constraint compares: NFC, then case-folded.

        The name itself keeps the authored case; two names that differ only by
        case (or by an equivalent Unicode composition) share this key and
        therefore collide. The alphabet is enforced by :meth:`normalize` and
        :meth:`validate`, not here: the fold is also the one discipline a
        vocabulary with a wider alphabet (a tag) reuses, so this method only
        normalises and folds.
        """
        return unicodedata.normalize("NFC", value).casefold()

    @classmethod
    def reject_reserved(cls, value: str) -> str:
        """Reject a reserved word, whatever its case."""
        if cls.is_reserved(value):
            raise ValueError(
                f"name {value!r} is reserved (case-insensitive): "
                f"{', '.join(sorted(cls.RESERVED))}"
            )
        return value

    @classmethod
    def is_reserved(cls, value: str) -> bool:
        """Whether ``value`` is a reserved word, ignoring case."""
        return value.casefold() in cls.RESERVED


type Name = Annotated[str, AfterValidator(NameRules.validate)]
