# src/rhosocial/cms/adapters/rest/representation.py
"""``format`` and ``scope`` on the REST document read route.

The route is generated from the ``document.get`` ActionSpec and already
returns the typed V envelope (or a typed error). This adapter wraps that
endpoint without reimplementing it: it validates the two representation
parameters, removes them from the request the action sees, and projects the
envelope's answer with the text renderer or the existing HTML renderer.

Nothing here reads persistence or decides who may read a document: the
action's access feature still runs first inside the wrapped endpoint, so an
anonymous or under-scoped caller gets exactly the 401/403 it got before.
"""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable, Mapping
from typing import Any
from urllib.parse import urlencode

from fastapi import Request, Response
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from pydantic import ValidationError as PydanticValidationError
from rhosocial.agentplane.actions import ActionSpec
from rhosocial.agentplane.errors import ValidationError
from rhosocial.agentplane.shell.rest.errors import error_payload, status_for

from ...views import DocumentDetailView
from ..text.render import (
    DocumentFormat,
    DocumentProjection,
    DocumentReadParameters,
    ScopeNotFoundError,
)

__all__ = ["CmsRestRepresentations", "DocumentReadEndpoint"]

#: The action whose REST route gains representation parameters.
DOCUMENT_READ = "document.get"


class DocumentReadEndpoint:
    """The document read endpoint with a representation in front of it.

    It keeps the original endpoint as the only way the action runs: the
    wrapper validates and strips the representation parameters, delegates,
    and projects a successful JSON answer. Errors (401, 403, 404, 422 from the
    action itself) pass through untouched.
    """

    def __init__(self, endpoint: Callable[[Request], Awaitable[Response]]) -> None:
        self._endpoint = endpoint

    async def answer(self, request: Request) -> Response:
        """Validate the representation, run the action, project its answer."""
        try:
            parameters = DocumentReadParameters.from_query(
                request.query_params,
                accept=request.headers.get("accept"),
            )
        except PydanticValidationError as exc:
            return self._invalid(exc)
        response = await self._endpoint(self._without_parameters(request))
        if parameters.is_default or response.status_code != 200:
            return response
        return self._project(response, parameters)

    @staticmethod
    def _without_parameters(request: Request) -> Request:
        """The same request with ``format``/``scope`` removed from the query.

        The action's input model rejects unknown fields (a typo must be an
        error), so the adapter consumes its own parameters before the action
        sees them. Every other query value -- including a forbidden
        ``user_id`` -- reaches the input model unchanged and is refused there.
        """
        scope = dict(request.scope)
        pairs = [
            (key, value)
            for key, value in request.query_params.multi_items()
            if key not in DocumentReadParameters.FIELDS
        ]
        scope["query_string"] = urlencode(pairs).encode("latin-1")
        return Request(scope, request.receive)

    @classmethod
    def _invalid(cls, exc: PydanticValidationError) -> JSONResponse:
        """A malformed ``format``/``scope`` is the framework's 422, not a 500."""
        error = ValidationError(
            "invalid representation parameters",
            details={
                "errors": exc.errors(
                    include_url=False,
                    include_input=False,
                    include_context=False,
                )
            },
        )
        return JSONResponse(status_code=422, content=error_payload(error))

    @classmethod
    def _project(
        cls,
        response: Response,
        parameters: DocumentReadParameters,
    ) -> Response:
        """Project a successful envelope, or answer a typed not-found."""
        if response.media_type != "application/json":
            return response
        try:
            detail = DocumentDetailView.model_validate(json.loads(bytes(response.body)))
        except (ValueError, PydanticValidationError):
            # Not the envelope this adapter knows: leave the answer alone
            # rather than turn a future shape change into a 500.
            return response
        try:
            projection = DocumentProjection.of(detail, parameters.format, parameters.scope)
        except ScopeNotFoundError as exc:
            return JSONResponse(status_code=status_for(exc), content=error_payload(exc))
        if parameters.format is DocumentFormat.BLOCKS:
            return JSONResponse(
                status_code=response.status_code,
                content=projection.detail(detail).as_dict(),
            )
        return Response(
            content=projection.body or "",
            media_type=parameters.format.media_type,
        )


class CmsRestRepresentations:
    """Install the CMS's REST representation layer over a generated router.

    It finds the route the shell generated for ``document.get`` by its declared
    path and method, and swaps the endpoint's callable for
    :class:`DocumentReadEndpoint`. The route object, its dependencies and its
    OpenAPI entry stay the shell's.
    """

    def __init__(self, specs: Mapping[str, ActionSpec]) -> None:
        self._specs = dict(specs)

    def install(self, router: Any, *, path_prefix: str = "") -> None:
        """Wrap the document read route of ``router`` when it carries one."""
        spec = self._specs.get(DOCUMENT_READ)
        if spec is None or spec.rest is None:
            return
        path = f"{path_prefix}{spec.rest.path}"
        for route in router.routes:
            if not isinstance(route, APIRoute) or route.path != path:
                continue
            if route.methods is None or spec.rest.method not in route.methods:
                continue
            original = route.dependant.call
            if original is None:
                continue
            self._wrap(route, DocumentReadEndpoint(original))
            self._document(route)
            return

    @classmethod
    def _document(cls, route: APIRoute) -> None:
        """Publish the two query parameters in the route's OpenAPI operation.

        They are consumed by this adapter rather than by the action's input
        model, so FastAPI cannot derive them from the endpoint signature;
        ``openapi_extra`` merges them next to the path parameter.
        """
        route.openapi_extra = {
            "parameters": [
                {
                    "name": "format",
                    "in": "query",
                    "required": False,
                    "schema": {
                        "type": "string",
                        "enum": [item.value for item in DocumentFormat],
                        "default": DocumentFormat.BLOCKS.value,
                    },
                    "description": (
                        "Representation of the head version's blocks: 'blocks' (default) "
                        "returns the JSON envelope; 'markdown', 'text' and 'html' return "
                        "the projected body with the matching media type."
                    ),
                },
                {
                    "name": "scope",
                    "in": "query",
                    "required": False,
                    "schema": {"type": "string", "default": "document"},
                    "description": (
                        "Content selection: 'document' (default), 'section:<name>' or "
                        "'block:<ref>[,<ref>...]' where a ref is a block id or block name."
                    ),
                },
            ]
        }

    @classmethod
    def _wrap(cls, route: APIRoute, endpoint: DocumentReadEndpoint) -> None:
        """Replace the route's callable, keeping its declaration intact."""

        async def represented(request: Request) -> Response:
            return await endpoint.answer(request)

        route.dependant.call = represented
        route.endpoint = represented
