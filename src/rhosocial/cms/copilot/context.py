# src/rhosocial/cms/copilot/context.py
"""Aggregate the current user's schedules and contacts for one copilot turn.

The service never names a user: each :class:`ToolCaller` is wired upstream with
the caller's already-verified credential, and the downstream servers scope
their own data. Aggregation is therefore only about tools, limits and failure
policy:

* a missing or failing downstream, or a malformed payload, degrades the
  context with a warning -- the turn continues on whatever did arrive;
* an authorization refusal is never swallowed: it propagates so the caller can
  stop the turn.

Reading goes through :class:`ToolSession` (one downstream plus the policy) and
the two collectors, so the same degradation rules apply to every tool.
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping, Sequence
from typing import Any

from pydantic import BaseModel, ConfigDict, ValidationError

from .contracts import ContactSummary, CopilotContext, ScheduleSummary
from .tools import ToolAuthorizationError, ToolCaller

__all__ = [
    "AsyncCopilotContextService",
    "ContactCollector",
    "ContextPart",
    "ItemList",
    "ScheduleCollector",
    "ToolReply",
    "ToolSession",
]

SCHEDULE = "schedule"
CONTACT = "contact"
LIST_SCHEDULES = "list_schedules"
SEARCH_SCHEDULES = "search_schedules"
LIST_CONTACTS = "list_contacts"
SEARCH_CONTACTS = "search_contacts"
GET_CONTACT_CARD = "get_contact_card"


class ToolReply(BaseModel):
    """One tool call's payload, or the warning that replaced it."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    payload: dict[str, Any] | None = None
    warning: str | None = None

    @property
    def error(self) -> str | None:
        """The tool-level error message a successful transport may return."""
        if self.payload is None:
            return None
        raw = self.payload.get("error")
        return None if raw is None else str(raw)


class ToolSession:
    """One named downstream and the failure policy around its tools."""

    def __init__(self, name: str, caller: ToolCaller | None) -> None:
        self.name = name
        self._caller = caller

    async def fetch(self, tool: str, arguments: Mapping[str, Any]) -> ToolReply:
        """Call *tool*, degrading everything except an authorization refusal."""
        if self._caller is None:
            return ToolReply(warning=f"{self.name}: no caller configured for {tool}")
        try:
            payload = await self._caller.call(tool, arguments)
        except Exception as error:  # noqa: BLE001 - refusals are filtered below
            status = ToolAuthorizationError.matches(error)
            if status is not None:
                if isinstance(error, ToolAuthorizationError):
                    raise
                raise ToolAuthorizationError(tool, str(error), status=status) from error
            return ToolReply(warning=f"{self.name}: {tool} failed: {error}")
        if not isinstance(payload, Mapping):
            return ToolReply(warning=f"{self.name}: {tool} returned a non-object payload")
        return ToolReply(payload=dict(payload))


class ItemList(BaseModel):
    """The ``items`` array of a paginated tool reply, or why it is unusable."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    source: str
    tool: str
    items: tuple[dict[str, Any], ...] = ()
    warnings: tuple[str, ...] = ()

    @classmethod
    def from_payload(cls, source: str, tool: str, payload: Mapping[str, Any]) -> ItemList:
        """Split a reply into usable item objects and per-item warnings."""
        raw = payload.get("items")
        if not isinstance(raw, Sequence) or isinstance(raw, (str, bytes, bytearray)):
            return cls(
                source=source,
                tool=tool,
                warnings=(f"{source}: {tool} returned no item list",),
            )
        items: list[dict[str, Any]] = []
        warnings: list[str] = []
        for index, item in enumerate(raw):
            if isinstance(item, Mapping):
                items.append(dict(item))
            else:
                warnings.append(f"{source}: {tool} item {index} is not an object")
        return cls(source=source, tool=tool, items=tuple(items), warnings=tuple(warnings))


class ContextPart(BaseModel):
    """One downstream's contribution to the aggregated context."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    schedules: tuple[ScheduleSummary, ...] = ()
    contacts: tuple[ContactSummary, ...] = ()
    warnings: tuple[str, ...] = ()


class ScheduleCollector:
    """Read schedules from one downstream into prompt-sized summaries."""

    def __init__(self, session: ToolSession) -> None:
        self._session = session

    async def collect(self, limit: int, *, keyword: str | None = None) -> ContextPart:
        """List (or search) schedules, keeping at most *limit* of them."""
        if limit <= 0:
            return ContextPart()
        tool = SEARCH_SCHEDULES if keyword else LIST_SCHEDULES
        arguments: dict[str, Any] = {"page": 1, "page_size": limit}
        if keyword:
            arguments["keyword"] = keyword
        reply = await self._session.fetch(tool, arguments)
        if reply.payload is None:
            return ContextPart(warnings=(reply.warning or f"{self._session.name}: {tool} failed",))
        if reply.error is not None:
            return ContextPart(warnings=(f"{self._session.name}: {tool}: {reply.error}",))
        listing = ItemList.from_payload(self._session.name, tool, reply.payload)
        summaries: list[ScheduleSummary] = []
        warnings = list(listing.warnings)
        for index, item in enumerate(listing.items[:limit]):
            try:
                summaries.append(ScheduleSummary.from_payload(item))
            except ValidationError:
                warnings.append(f"{self._session.name}: {tool} item {index} is malformed")
        return ContextPart(schedules=tuple(summaries), warnings=tuple(warnings))


class ContactCollector:
    """Read contacts from one downstream, enriching each with its card."""

    def __init__(self, session: ToolSession) -> None:
        self._session = session

    async def collect(self, limit: int, *, keyword: str | None = None) -> ContextPart:
        """List (or search) contacts, keeping at most *limit* of them."""
        if limit <= 0:
            return ContextPart()
        tool = SEARCH_CONTACTS if keyword else LIST_CONTACTS
        arguments: dict[str, Any] = {"page": 1, "page_size": limit}
        if keyword:
            arguments["keyword"] = keyword
        reply = await self._session.fetch(tool, arguments)
        if reply.payload is None:
            return ContextPart(warnings=(reply.warning or f"{self._session.name}: {tool} failed",))
        if reply.error is not None:
            return ContextPart(warnings=(f"{self._session.name}: {tool}: {reply.error}",))
        listing = ItemList.from_payload(self._session.name, tool, reply.payload)
        contacts: list[ContactSummary] = []
        warnings = list(listing.warnings)
        for index, item in enumerate(listing.items[:limit]):
            try:
                contact = ContactSummary.from_payload(item)
            except ValidationError:
                warnings.append(f"{self._session.name}: {tool} item {index} is malformed")
                continue
            if contact.primary_contact_point is None:
                contact, card_warning = await self.with_card(contact)
                if card_warning is not None:
                    warnings.append(card_warning)
            contacts.append(contact)
        return ContextPart(contacts=tuple(contacts), warnings=tuple(warnings))

    async def with_card(self, contact: ContactSummary) -> tuple[ContactSummary, str | None]:
        """Best-effort card lookup: the list summary survives a missing card."""
        reply = await self._session.fetch(GET_CONTACT_CARD, {"contact_id": contact.id})
        if reply.payload is None:
            return contact, reply.warning
        if reply.error is not None:
            return contact, f"{self._session.name}: {GET_CONTACT_CARD}: {reply.error}"
        try:
            card = ContactSummary.from_payload(reply.payload)
        except ValidationError:
            return contact, f"{self._session.name}: {GET_CONTACT_CARD} returned a malformed card"
        return card.model_copy(update={"company": card.company or contact.company}), None


class AsyncCopilotContextService:
    """Aggregate the current user's schedules and contacts for one turn."""

    MAX_ITEMS = 20

    def __init__(self, callers: Mapping[str, ToolCaller]) -> None:
        self._schedules = ScheduleCollector(ToolSession(SCHEDULE, callers.get(SCHEDULE)))
        self._contacts = ContactCollector(ToolSession(CONTACT, callers.get(CONTACT)))

    @classmethod
    def limit(cls, value: int) -> int:
        """Validate one requested limit and cap it at :attr:`MAX_ITEMS`."""
        if isinstance(value, bool) or not isinstance(value, int):
            raise TypeError(f"a context limit must be an integer, not {type(value).__name__}")
        if value < 0:
            raise ValueError(f"a context limit must not be negative, got {value}")
        return min(value, cls.MAX_ITEMS)

    async def gather(self, *, schedule_limit: int = 5, contact_limit: int = 5) -> CopilotContext:
        """Read the current user's schedules and contacts, degrading on failure."""
        return await self.collect(
            keyword=None, schedule_limit=schedule_limit, contact_limit=contact_limit
        )

    async def search(
        self, keyword: str, *, schedule_limit: int = 5, contact_limit: int = 5
    ) -> CopilotContext:
        """Read only what matches *keyword*; same limits and failure policy."""
        clean = (keyword or "").strip()
        if not clean:
            raise ValueError("a copilot search needs a non-empty keyword")
        return await self.collect(
            keyword=clean, schedule_limit=schedule_limit, contact_limit=contact_limit
        )

    async def collect(
        self, *, keyword: str | None, schedule_limit: int, contact_limit: int
    ) -> CopilotContext:
        """The shared gathering path behind :meth:`gather` and :meth:`search`."""
        results = await asyncio.gather(
            self._schedules.collect(self.limit(schedule_limit), keyword=keyword),
            self._contacts.collect(self.limit(contact_limit), keyword=keyword),
            return_exceptions=True,
        )
        parts: list[ContextPart] = []
        for result in results:
            if isinstance(result, BaseException):
                raise result
            parts.append(result)
        return CopilotContext(
            schedules=parts[0].schedules,
            contacts=parts[1].contacts,
            warnings=parts[0].warnings + parts[1].warnings,
        )
