# src/rhosocial/cms/repositories/search.py
"""The search port, its ActiveRecord implementation and its in-memory fake.

The port is domain-typed: callers pass a :class:`SearchRequest` and a
:class:`Viewer`, and receive ranked candidates -- never a row model, never SQL.

The ActiveRecord implementation is the one place this package writes a
projection query by hand. The design document allows that explicitly: the
lexical filter is ``tsvector @@ tsquery`` over a GIN index, the rank is
``ts_rank_cd`` and the snippet is ``ts_headline`` -- PostgreSQL text-search
constructs the expression layer does not model. The rule that survives is the
one that matters: no caller value is ever interpolated into SQL text. Every
variable is a ``%s`` bind parameter collected by :class:`BindParameters`; only
fixed fragments and the column alias (an internal constant) are assembled.

Visibility is part of that query, not a post-filter: filtering a page after
the fact would return pages of invisible rows. :class:`VisibilityPredicate` renders
the audience rules of :mod:`rhosocial.cms.domain.visibility` as a predicate over
``documents.visibility`` with the caller's subject and groups as parameters --
identity comes from the credential, never from a request field.
"""

from __future__ import annotations

import difflib
import json
from abc import ABC, abstractmethod
from collections.abc import AsyncIterator, Iterable, Mapping, Sequence
from contextlib import asynccontextmanager
from typing import Any, cast
from uuid import UUID

from pydantic import BaseModel, ConfigDict
from rhosocial.activerecord.backend.expression import (
    AnyPredicate,
    ComparisonPredicate,
    ExistsPredicate,
    IsNullPredicate,
    LogicalPredicate,
    ParenthesizedExpression,
    QueryStatement,
    Subquery,
    TableFunctionExpression,
)
from rhosocial.activerecord.backend.expression.column_types.column import Column
from rhosocial.activerecord.backend.expression.functions.cast_expression import (
    CastExpression,
)
from rhosocial.activerecord.backend.expression.functions.function_call import FunctionCall
from rhosocial.activerecord.backend.expression.types.array import ArrayType
from rhosocial.activerecord.backend.expression.types.datetime_ import TimestampTzType
from rhosocial.activerecord.backend.expression.types.string import TextType
from rhosocial.activerecord.backend.expression.value_types.parameter import Parameter
from rhosocial.activerecord.backend.impl.postgres.functions.json import (
    jsonb_array_elements_text,
    jsonb_get,
    jsonb_get_text,
)

from ..domain import (
    CjkBigrams,
    Document,
    DocumentVersion,
    Headline,
    LexicalRanker,
    SearchCandidate,
    SearchDocument,
    SearchFilters,
    SearchLanguage,
    SearchPage,
    SearchProjection,
    SearchRequest,
    SearchScope,
    SearchSort,
    SearchSuggestion,
    SearchSuggestionKind,
    SearchSuggestRequest,
    SearchTextProjector,
    Viewer,
)
from ..models import DocumentSearchModel
from ..storage import ConnectionSource
from .documents import DocumentDetail

__all__ = [
    "ActiveRecordSearchRepository",
    "InMemorySearchRepository",
    "LexicalSearchQuery",
    "ProjectionQuery",
    "SearchRepository",
    "SearchStatement",
    "BindParameters",
    "SuggestionQuery",
    "VisibilityPredicate",
]


class BindParameters:
    """An ordered bind-parameter list that hands back its placeholder.

    ``add`` returns the literal ``%s`` the caller embeds, so the order of the
    parameters is the order the placeholders appear in the assembled text --
    one list, one order, no counting by hand.
    """

    def __init__(self) -> None:
        self._values: list[Any] = []

    def add(self, value: Any) -> str:
        """Append one value and return its placeholder."""
        self._values.append(value)
        return "%s"

    @property
    def values(self) -> tuple[Any, ...]:
        """The bound values, in placeholder order."""
        return tuple(self._values)


class SearchStatement(BaseModel):
    """One parameterised statement: SQL text plus its binds."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    sql: str
    params: tuple[Any, ...] = ()


class VisibilityPredicate:
    """The audience rules of ``domain/visibility.py`` as one expression tree.

    Every branch is a typed node -- JSONB extraction, a cast, the array element
    function and the ``ANY`` / ``EXISTS`` predicates -- so the statement is
    rendered by the expression layer, never assembled as text. Expiry is
    checked before the audience, and the owner override comes first, exactly
    like :meth:`Visibility.grants`.
    """

    @classmethod
    def of(cls, dialect: Any, alias: str, viewer: Viewer) -> Any:
        """The predicate for one table alias (an internal constant)."""
        policy = Column(dialect, "visibility", alias)
        audience = jsonb_get_text(dialect, policy, "audience")
        expires_at = jsonb_get_text(dialect, policy, "expires_at")
        subjects = jsonb_get(dialect, policy, "subjects")
        owner = ComparisonPredicate(
            dialect,
            "=",
            Column(dialect, "created_by", alias),
            Parameter(dialect, viewer.subject),
        )
        not_expired = LogicalPredicate(
            dialect,
            "OR",
            IsNullPredicate(dialect, expires_at),
            ComparisonPredicate(
                dialect,
                ">",
                CastExpression(dialect, expires_at, TimestampTzType(dialect)),
                FunctionCall(dialect, "now"),
            ),
        )
        users = LogicalPredicate(
            dialect,
            "AND",
            cls.audience_is(dialect, audience, "users"),
            AnyPredicate(
                dialect,
                Parameter(dialect, viewer.subject),
                "=",
                Subquery(
                    dialect,
                    QueryStatement(
                        dialect,
                        select=[jsonb_array_elements_text(dialect, subjects)],
                    ),
                ),
            ),
        )
        groups = LogicalPredicate(
            dialect,
            "AND",
            cls.audience_is(dialect, audience, "groups"),
            ExistsPredicate(
                dialect,
                Subquery(
                    dialect,
                    QueryStatement(
                        dialect,
                        select=[Parameter(dialect, 1)],
                        from_=TableFunctionExpression(
                            dialect,
                            "jsonb_array_elements_text",
                            subjects,
                            alias="g",
                            column_names=["g"],
                        ),
                        where=AnyPredicate(
                            dialect,
                            Column(dialect, "g"),
                            "=",
                            CastExpression(
                                dialect,
                                Parameter(dialect, sorted(viewer.groups)),
                                ArrayType(dialect, element_type=TextType(dialect)),
                            ),
                        ),
                    ),
                ),
            ),
        )
        audience_ok = LogicalPredicate(
            dialect,
            "OR",
            cls.audience_is(dialect, audience, "public"),
            cls.audience_is(dialect, audience, "organization"),
            users,
            groups,
        )
        return ParenthesizedExpression(
            dialect,
            LogicalPredicate(
                dialect,
                "OR",
                owner,
                LogicalPredicate(dialect, "AND", not_expired, audience_ok),
            ),
        )

    @classmethod
    def audience_is(cls, dialect: Any, audience: Any, value: str) -> Any:
        """``audience = value`` with the value bound, never spelled."""
        return ComparisonPredicate(dialect, "=", audience, Parameter(dialect, value))

    @classmethod
    def predicate(
        cls,
        dialect: Any,
        alias: str,
        viewer: Viewer,
        parameters: BindParameters,
    ) -> str:
        """Render for callers that still embed fragments; binds keep their order."""
        sql, params = cls.of(dialect, alias, viewer).to_sql()
        for value in params:
            parameters.add(value)
        return sql


class LexicalSearchQuery:
    """Compiles one lexical search into parameterised SQL.

    The shape is the design's: a ``visible`` CTE (head/version/published join,
    audience predicate, structured filters), one tsquery per distinct
    configuration so the GIN index sees a constant operand, a weighted
    ``ts_rank_cd(..., 32)`` rank, an optional bigram branch folded in with
    ``greatest``, and ``ts_headline`` for the snippet.
    """

    HEADLINE_OPTIONS = "StartSel=<mark>, StopSel=</mark>, MaxWords=25, MinWords=8, MaxFragments=1"
    CJK_PRIMARIES = "('zh', 'ja', 'ko')"

    @classmethod
    def compile(cls, request: SearchRequest, viewer: Viewer, dialect: Any) -> SearchStatement:
        """Compile one request for one caller."""
        parameters = BindParameters()
        visible = cls.visible_cte(request, viewer, parameters, dialect)
        languages = parameters.add(list(SearchLanguage.for_locales(request.filters.locales)))
        text = parameters.add(request.text)
        cjk = CjkBigrams.present(request.text)
        cjk_rank = parameters.add(request.text) if cjk else ""
        cjk_match = parameters.add(request.text) if cjk else ""
        headline = parameters.add(request.text)
        limit = parameters.add(request.limit + 1)
        offset = parameters.add(request.offset) if request.offset else ""
        return SearchStatement(
            sql=cls.assemble(
                visible=visible,
                languages=languages,
                text=text,
                cjk=cjk,
                cjk_rank=cjk_rank,
                cjk_match=cjk_match,
                headline=headline,
                limit=limit,
                offset=offset,
                sort=request.filters.sort,
            ),
            params=parameters.values,
        )

    @classmethod
    def visible_cte(
        cls,
        request: SearchRequest,
        viewer: Viewer,
        parameters: BindParameters,
        dialect: Any,
    ) -> str:
        """The projection rows this caller may read, narrowed by the request."""
        joins = [
            'JOIN "documents" d ON d."id" = s."document_id"',
            'JOIN "document_versions" v ON v."id" = s."version_id"',
        ]
        scope = 'd."head_version_id" = s."version_id"'
        if request.scope is SearchScope.VERSION:
            scope = f's."version_id" = {parameters.add(request.version_id)}'
        elif request.scope is SearchScope.PUBLISHED:
            channels = parameters.add(list(request.filters.channels or ("web",)))
            joins.append(
                'JOIN "publications" pub ON pub."document_id" = d."id"'
                ' AND pub."version_id" = s."version_id" AND pub."active"'
                f' AND pub."channel" = ANY({channels})'
            )
        conditions = ['d."deleted_at" IS NULL', scope]
        conditions.append(VisibilityPredicate.predicate(dialect, "d", viewer, parameters))
        conditions.extend(cls.filter_conditions(request.filters, parameters))
        joined = "\n  ".join(joins)
        narrowed = "\n   AND ".join(conditions)
        return (
            'SELECT s."version_id", s."document_id", s."locale", s."lang",'
            ' s."title", s."body", s."tsv", s."tsv_cjk"\n'
            f'  FROM "document_search" s\n  {joined}\n'
            f" WHERE {narrowed}"
        )

    @classmethod
    def filter_conditions(
        cls,
        filters: SearchFilters,
        parameters: BindParameters,
    ) -> list[str]:
        """The structured filters, each as a bound predicate."""
        conditions: list[str] = []
        if filters.locales:
            placeholder = parameters.add(list(filters.locales_as_tags()))
            conditions.append(f'd."locale" = ANY({placeholder})')
        if filters.collection_ids:
            placeholder = parameters.add(list(filters.collection_ids))
            conditions.append(f'd."collection_id" = ANY({placeholder})')
        if filters.tag_ids:
            placeholder = parameters.add(list(filters.tag_ids))
            conditions.append(
                'EXISTS (SELECT 1 FROM "document_tags" dt'
                f' WHERE dt."document_id" = d."id" AND dt."tag_id" = ANY({placeholder}))'
            )
        if filters.block_types:
            conditions.append(cls.block_type_predicate(filters, parameters))
        if filters.status:
            placeholder = parameters.add(list(filters.statuses_as_values()))
            conditions.append(f'd."status" = ANY({placeholder})')
        if filters.updated_after is not None:
            placeholder = parameters.add(filters.updated_after)
            conditions.append(f'd."updated_at" >= {placeholder}')
        if filters.updated_before is not None:
            placeholder = parameters.add(filters.updated_before)
            conditions.append(f'd."updated_at" <= {placeholder}')
        return conditions

    @classmethod
    def block_type_predicate(cls, filters: SearchFilters, parameters: BindParameters) -> str:
        """A predicate matching any requested block type anywhere in the tree.

        One ``jsonb_path_exists`` per type: the type value is bound (as the
        path's ``$kind`` variable, in the variables object), so a filter never
        becomes SQL text. ``$.**.type`` is the recursive walk the design warns
        to use only where duplicate matches are harmless -- existence is
        exactly that case.
        """
        alternatives: list[str] = []
        for kind in filters.block_types:
            value = parameters.add(kind.value)
            alternatives.append(
                "jsonb_path_exists(v.\"blocks\", '$.**.type ? (@ == $kind)'::jsonpath,"
                f" jsonb_build_object('kind', {value}::text))"
            )
        return "(" + " OR ".join(alternatives) + ")"

    @classmethod
    def assemble(
        cls,
        *,
        visible: str,
        languages: str,
        text: str,
        cjk: bool,
        cjk_rank: str,
        cjk_match: str,
        headline: str,
        limit: str,
        offset: str,
        sort: SearchSort,
    ) -> str:
        """Join the CTEs and the final projection around the bound fragments."""
        cjk_cte = ""
        cjk_join = ""
        rank = 'l."lexical"'
        if cjk:
            cjk_cte = (
                ",\n cjk AS (\n"
                '    SELECT v."document_id", v."version_id",'
                f' max(ts_rank_cd(v."tsv_cjk", "search_cjk_query"({cjk_rank}), 32)) AS "cjk"\n'
                "      FROM visible v\n"
                f'     WHERE v."tsv_cjk" @@ "search_cjk_query"({cjk_match})\n'
                f"       AND split_part(lower(v.\"locale\"), '-', 1) IN {cls.CJK_PRIMARIES}\n"
                '     GROUP BY v."document_id", v."version_id"\n'
                ")"
            )
            cjk_join = ' LEFT JOIN cjk c ON c."version_id" = l."version_id"'
            rank = 'greatest(l."lexical", coalesce(c."cjk", 0))'
        return (
            f"WITH visible AS (\n{visible}\n"
            "), langs AS (\n"
            f'    SELECT unnest({languages}::text[])::regconfig AS "lang"\n'
            "), q AS (\n"
            '    SELECT l."lang", websearch_to_tsquery(l."lang",'
            f' {text}) AS "ts"\n'
            "      FROM langs l\n"
            "), lex AS (\n"
            '    SELECT v."document_id", v."version_id", v."title", v."body",'
            ' v."locale", v."lang",\n'
            '           max(ts_rank_cd(v."tsv", q."ts", 32)) AS "lexical"\n'
            "      FROM visible v\n"
            '      JOIN q ON q."lang" = v."lang"\n'
            '     WHERE v."tsv" @@ q."ts"\n'
            '     GROUP BY v."document_id", v."version_id", v."title",'
            ' v."body", v."locale", v."lang"\n'
            f"){cjk_cte},\n scored AS (\n"
            '    SELECT l."document_id", l."version_id", l."title", l."body",'
            ' l."locale", l."lang",\n'
            f'           {rank} AS "rank_score"\n'
            f"      FROM lex l{cjk_join}\n"
            ")\n"
            'SELECT sc."document_id", sc."version_id", sc."title", sc."locale",'
            ' sc."rank_score",\n'
            '       ts_headline(sc."lang", sc."title" || \' \' || sc."body",\n'
            f'                   websearch_to_tsquery(sc."lang", {headline}),\n'
            f"                   '{cls.HEADLINE_OPTIONS}') AS \"headline\",\n"
            '       d."slug", d."updated_at", d."collection_id", d."tags", d."status"\n'
            "  FROM scored sc\n"
            '  JOIN "documents" d ON d."id" = sc."document_id"\n'
            f" ORDER BY {cls.order(sort)}\n"
            f" LIMIT {limit}" + (f"\n OFFSET {offset}" if offset else "")
        )

    @classmethod
    def order(cls, sort: SearchSort) -> str:
        """The stable order of the page, always ending in the document id."""
        if sort is SearchSort.RECENT:
            return 'd."updated_at" DESC, sc."rank_score" DESC, sc."document_id"'
        if sort is SearchSort.TITLE:
            return 'd."title" ASC, sc."rank_score" DESC, sc."document_id"'
        return 'sc."rank_score" DESC, d."updated_at" DESC, sc."document_id"'


class ProjectionQuery:
    """The one-statement backfill of a projection row.

    The live path is the database trigger; this is the derivable backfill the
    design keeps for history and for a changed extractor. The text comes from
    the Python projector, the vectors are computed by the database (the same
    functions the trigger uses), and a duplicate version is a no-op.
    """

    @classmethod
    def compile(
        cls,
        document: Document,
        version: DocumentVersion,
        *,
        extractor_version: int,
    ) -> SearchStatement:
        """Render the insert for one (document, version) pair."""
        parameters = BindParameters()
        projection = SearchTextProjector.project(version.blocks)
        values = [
            parameters.add(version.id),
            parameters.add(document.id),
            parameters.add(document.locale.root),
            parameters.add(document.locale.root),
            parameters.add(version.title),
            parameters.add(projection.body),
            parameters.add(document.locale.root),
            parameters.add(version.title),
            parameters.add(document.locale.root),
            parameters.add(version.summary or ""),
            parameters.add(document.locale.root),
            parameters.add(projection.body),
            parameters.add(projection.body),
            parameters.add(projection.block_count),
            parameters.add(extractor_version),
        ]
        sql = (
            'INSERT INTO "document_search"\n'
            '    ("version_id", "document_id", "locale", "lang", "title", "body",'
            ' "tsv", "tsv_cjk", "block_count", "extractor_version", "created_at")\n'
            f'VALUES ({values[0]}, {values[1]}, {values[2]}, "search_lang"({values[3]}),'
            f" {values[4]}, {values[5]},\n"
            f"        setweight(to_tsvector(\"search_lang\"({values[6]}), {values[7]}), 'A')\n"
            f'     || setweight(to_tsvector("search_lang"({values[8]}),'
            f" coalesce({values[9]}, '')), 'B')\n"
            f"     || setweight(to_tsvector(\"search_lang\"({values[10]}), {values[11]}), 'C'),\n"
            f"        nullif(\"search_cjk\"({values[12]}), ''::tsvector),"
            f" {values[13]}, {values[14]}, now())\n"
            'ON CONFLICT ("version_id") DO NOTHING'
        )
        return SearchStatement(sql=sql, params=parameters.values)


class SuggestionQuery:
    """Compiles title/tag completion into parameterised SQL.

    The prefix branches use the btree range (``lower(x) >= q AND lower(x) <
    q || U+10FFFF``); the fuzzy branches are only emitted when the operator
    installed ``pg_trgm`` (the caller probes ``to_regprocedure``). Without it,
    completion degrades to prefix matching, never fails.
    """

    FUZZY_TITLE_THRESHOLD = 0.5
    FUZZY_TAG_THRESHOLD = 0.3

    @classmethod
    def compile(
        cls,
        request: SearchSuggestRequest,
        viewer: Viewer,
        dialect: Any,
        *,
        trigram: bool,
    ) -> SearchStatement:
        """Compile one completion request for one caller."""
        parameters = BindParameters()
        branches: list[str] = []
        if request.wants(SearchSuggestionKind.TITLE):
            branches.append(cls.title_prefix(request, viewer, parameters, dialect))
            if trigram:
                branches.append(cls.title_fuzzy(request, viewer, parameters, dialect))
        if request.wants(SearchSuggestionKind.TAG):
            branches.append(cls.tag_prefix(request, parameters))
            if trigram:
                branches.append(cls.tag_fuzzy(request, parameters))
        limit = parameters.add(request.limit)
        sql = (
            'SELECT "id", "label", "kind", "score" FROM (\n'
            + "\nUNION ALL\n".join(f"    {branch}" for branch in branches)
            + "\n) AS suggestions\n"
            ' ORDER BY "bucket", "score" DESC, "label"\n'
            f" LIMIT {limit}"
        )
        return SearchStatement(sql=sql, params=parameters.values)

    @classmethod
    def title_prefix(
        cls,
        request: SearchSuggestRequest,
        viewer: Viewer,
        parameters: BindParameters,
        dialect: Any,
    ) -> str:
        """The btree range over ``lower(title)``, visibility included."""
        lower = parameters.add(request.prefix.casefold())
        upper = parameters.add(request.prefix.casefold() + chr(0x10FFFF))
        visibility = VisibilityPredicate.predicate(dialect, "d", viewer, parameters)
        limit = parameters.add(request.limit)
        return (
            'SELECT d."id" AS "id", d."title" AS "label", \'title\' AS "kind",\n'
            '           1.0::real AS "score", 0 AS "bucket"\n'
            '      FROM "documents" d\n'
            '     WHERE d."deleted_at" IS NULL\n'
            f'       AND lower(d."title") >= {lower}\n'
            f'       AND lower(d."title") < {upper}\n'
            f"       AND {visibility}\n"
            '     ORDER BY lower(d."title")\n'
            f"     LIMIT {limit}"
        )

    @classmethod
    def title_fuzzy(
        cls,
        request: SearchSuggestRequest,
        viewer: Viewer,
        parameters: BindParameters,
        dialect: Any,
    ) -> str:
        """Trigram word similarity over ``lower(title)``, capped."""
        needle = parameters.add(request.prefix.casefold())
        visibility = VisibilityPredicate.predicate(dialect, "d", viewer, parameters)
        limit = parameters.add(request.limit)
        return (
            'SELECT d."id" AS "id", d."title" AS "label", \'title\' AS "kind",\n'
            '           w."similarity" AS "score", 1 AS "bucket"\n'
            '      FROM "documents" d\n'
            "      CROSS JOIN LATERAL (\n"
            f'          SELECT word_similarity({needle}, lower(d."title")) AS "similarity"\n'
            "      ) w\n"
            '     WHERE d."deleted_at" IS NULL\n'
            f'       AND w."similarity" >= {cls.FUZZY_TITLE_THRESHOLD}\n'
            f"       AND {visibility}\n"
            '     ORDER BY w."similarity" DESC\n'
            f"     LIMIT {limit}"
        )

    @classmethod
    def tag_prefix(cls, request: SearchSuggestRequest, parameters: BindParameters) -> str:
        """The btree range over ``lower(tags.name)``."""
        lower = parameters.add(request.prefix.casefold())
        upper = parameters.add(request.prefix.casefold() + chr(0x10FFFF))
        limit = parameters.add(20)
        return (
            'SELECT t."id" AS "id", t."name" AS "label", \'tag\' AS "kind",\n'
            '           1.0::real AS "score", 2 AS "bucket"\n'
            '      FROM "tags" t\n'
            f'     WHERE lower(t."name") >= {lower}\n'
            f'       AND lower(t."name") < {upper}\n'
            '     ORDER BY lower(t."name")\n'
            f"     LIMIT least({limit}, 20)"
        )

    @classmethod
    def tag_fuzzy(cls, request: SearchSuggestRequest, parameters: BindParameters) -> str:
        """Trigram similarity over ``lower(tags.name)``, capped at 20."""
        needle = parameters.add(request.prefix.casefold())
        limit = parameters.add(20)
        return (
            'SELECT t."id" AS "id", t."name" AS "label", \'tag\' AS "kind",\n'
            '           w."similarity" AS "score", 3 AS "bucket"\n'
            '      FROM "tags" t\n'
            "      CROSS JOIN LATERAL (\n"
            f'          SELECT word_similarity({needle}, lower(t."name")) AS "similarity"\n'
            "      ) w\n"
            f'     WHERE w."similarity" >= {cls.FUZZY_TAG_THRESHOLD}\n'
            '     ORDER BY w."similarity" DESC\n'
            f"     LIMIT least({limit}, 20)"
        )


class SearchRepository(ABC):
    """Persistence port of the lexical index and the completion vocabulary."""

    @abstractmethod
    async def search(self, request: SearchRequest, viewer: Viewer) -> SearchPage:
        """Return one bounded page of hits the caller may read."""

    @abstractmethod
    async def suggest(
        self,
        request: SearchSuggestRequest,
        viewer: Viewer,
    ) -> tuple[SearchSuggestion, ...]:
        """Return bounded completions, never document content."""

    @abstractmethod
    async def project(self, document: Document, version: DocumentVersion) -> None:
        """Write one projection row (backfill; the live path is the trigger)."""


class ActiveRecordSearchRepository(SearchRepository):
    """Reads the projection through parameterised SQL over the CMS pool."""

    def __init__(self, connections: ConnectionSource | None = None) -> None:
        self._connections = connections

    @asynccontextmanager
    async def _scope(self) -> AsyncIterator[Any]:
        """Yield the backend of this SQL section (pooled or class-level)."""
        if self._connections is None:
            yield DocumentSearchModel.backend()
            return
        async with self._connections.connection() as backend:
            yield backend

    async def search(self, request: SearchRequest, viewer: Viewer) -> SearchPage:
        async with self._scope() as backend:
            statement = LexicalSearchQuery.compile(request, viewer, backend.dialect)
            result = await backend.execute(statement.sql, statement.params)
        rows = cast(list[dict[str, Any]], result.data or [])
        page = rows[: request.limit]
        return SearchPage(
            items=tuple(self.candidate(row) for row in page),
            truncated=len(rows) > request.limit,
        )

    async def suggest(
        self,
        request: SearchSuggestRequest,
        viewer: Viewer,
    ) -> tuple[SearchSuggestion, ...]:
        async with self._scope() as backend:
            available = await self.trigram_available(backend)
            statement = SuggestionQuery.compile(
                request, viewer, backend.dialect, trigram=available
            )
            result = await backend.execute(statement.sql, statement.params)
        rows = cast(list[dict[str, Any]], result.data or [])
        return tuple(self.suggestion(row) for row in rows)

    async def project(self, document: Document, version: DocumentVersion) -> None:
        statement = ProjectionQuery.compile(
            document,
            version,
            extractor_version=1,
        )
        async with self._scope() as backend:
            await backend.execute(statement.sql, statement.params)

    @staticmethod
    async def trigram_available(backend: Any) -> bool:
        """Whether ``pg_trgm`` is installed, probed (never assumed) per call."""
        result = await backend.execute(
            "SELECT to_regprocedure('word_similarity(text,text)') IS NOT NULL AS available"
        )
        rows = cast(list[dict[str, Any]], result.data or [])
        return bool(rows and rows[0].get("available"))

    @classmethod
    def candidate(cls, row: Mapping[str, Any]) -> SearchCandidate:
        """Map one SQL row into the domain candidate."""
        score = float(row.get("rank_score") or 0.0)
        return SearchCandidate(
            document=SearchDocument(
                document_id=row["document_id"],
                version_id=row["version_id"],
                slug=str(row.get("slug") or ""),
                locale=str(row.get("locale") or ""),
                title=str(row.get("title") or ""),
                updated_at=row["updated_at"],
                collection_id=row.get("collection_id"),
                tags=cls.tags_of(row.get("tags")),
                status=row.get("status"),
            ),
            score=score,
            lexical=score,
            headline=str(row.get("headline") or ""),
        )

    @staticmethod
    def tags_of(value: Any) -> tuple[str, ...]:
        """A JSONB tag list as a tuple, tolerating a raw JSON string."""
        if value is None:
            return ()
        if isinstance(value, str):
            value = json.loads(value)
        return tuple(str(item) for item in value)

    @classmethod
    def suggestion(cls, row: Mapping[str, Any]) -> SearchSuggestion:
        """Map one completion row into the domain value."""
        return SearchSuggestion(
            id=row["id"],
            label=str(row.get("label") or ""),
            kind=SearchSuggestionKind(row["kind"]),
            score=min(1.0, max(0.0, float(row.get("score") or 0.0))),
        )


class SuggestionScore:
    """How well one vocabulary entry answers a completion prefix.

    A prefix hit always outranks a fuzzy one: the score starts at 1 and loses a
    little for every extra character; a non-prefix entry is scored by sequence
    similarity and kept only above half, so short CJK or Arabic words (where
    trigram similarity is unusable) still complete by prefix.
    """

    PREFIX: float = 1.0
    PREFIX_PENALTY: float = 0.4
    FUZZY_FLOOR: float = 0.5

    @classmethod
    def of(cls, prefix: str, label: str) -> float:
        """The score in ``[0, 1]``, zero when the entry is not a suggestion."""
        if not prefix:
            return 0.0
        if label.startswith(prefix):
            extra = len(label) - len(prefix)
            return cls.PREFIX - cls.PREFIX_PENALTY * extra / max(len(label), 1)
        ratio = difflib.SequenceMatcher(None, prefix, label).ratio()
        return ratio if ratio >= cls.FUZZY_FLOOR else 0.0


class InMemorySearchRepository(SearchRepository):
    """A dictionary-backed :class:`SearchRepository` over domain aggregates.

    It runs the same pipeline as the SQL one -- scope, audience, filters,
    projection, ranking, headline -- in Python, so the whole query path is
    testable without a database. Tag and publication lookups are injected
    because the in-memory document value carries names, not ids.
    """

    def __init__(
        self,
        details: Iterable[DocumentDetail] = (),
        *,
        versions: Iterable[DocumentVersion] = (),
        tag_ids: Mapping[UUID, tuple[UUID, ...]] | None = None,
        published: Mapping[UUID, tuple[UUID, ...]] | None = None,
        tags: Iterable[tuple[UUID, str]] = (),
    ) -> None:
        self._details: dict[UUID, DocumentDetail] = {
            detail.document.id: detail for detail in details
        }
        self._versions: dict[UUID, dict[UUID, DocumentVersion]] = {}
        for detail in self._details.values():
            if detail.head is not None:
                self._versions.setdefault(detail.document.id, {})[detail.head.id] = detail.head
        for version in versions:
            self._versions.setdefault(version.document_id, {})[version.id] = version
        self._tag_ids = dict(tag_ids or {})
        self._published = dict(published or {})
        self._tags = dict(tags)
        self._projections: dict[UUID, SearchProjection] = {}

    async def search(self, request: SearchRequest, viewer: Viewer) -> SearchPage:
        terms = request.terms
        candidates: list[SearchCandidate] = []
        for document_id, detail in self._details.items():
            document = detail.document
            if document.deleted_at is not None or not document.is_visible_to(viewer):
                continue
            for version in self.scoped_versions(document_id, detail, request):
                if not self.passes(document, version, request.filters):
                    continue
                projection = self.projection_of(version)
                rank = LexicalRanker.rank(
                    title=document.title,
                    summary=version.summary,
                    body=projection.body,
                    terms=terms,
                )
                if rank.score <= 0.0:
                    continue
                candidates.append(
                    SearchCandidate(
                        document=SearchDocument(
                            document_id=document.id,
                            version_id=version.id,
                            slug=document.slug,
                            locale=document.locale.root,
                            title=document.title,
                            updated_at=document.updated_at,
                            collection_id=document.collection_id,
                            tags=document.tags,
                            status=document.status,
                        ),
                        score=rank.score,
                        lexical=rank.score,
                        headline=Headline.of(f"{document.title} {projection.body}", terms),
                    )
                )
        ordered = self.ordered(candidates, request.filters.sort)
        window = ordered[request.offset : request.offset + request.limit]
        return SearchPage(
            items=tuple(window),
            truncated=len(ordered) > request.offset + request.limit,
        )

    async def suggest(
        self,
        request: SearchSuggestRequest,
        viewer: Viewer,
    ) -> tuple[SearchSuggestion, ...]:
        prefix = request.prefix.casefold()
        found: list[SearchSuggestion] = []
        if request.wants(SearchSuggestionKind.TITLE):
            for detail in self._details.values():
                document = detail.document
                if document.deleted_at is not None or not document.is_visible_to(viewer):
                    continue
                score = SuggestionScore.of(prefix, document.title.casefold())
                if score > 0.0:
                    found.append(
                        SearchSuggestion(
                            id=document.id,
                            label=document.title,
                            kind=SearchSuggestionKind.TITLE,
                            score=score,
                        )
                    )
        if request.wants(SearchSuggestionKind.TAG):
            for tag_id, name in self._tags.items():
                score = SuggestionScore.of(prefix, name.casefold())
                if score > 0.0:
                    found.append(
                        SearchSuggestion(
                            id=tag_id,
                            label=name,
                            kind=SearchSuggestionKind.TAG,
                            score=score,
                        )
                    )
        unique: dict[tuple[str, str], SearchSuggestion] = {}
        for suggestion in found:
            unique.setdefault((suggestion.kind.value, suggestion.label), suggestion)
        ordered = sorted(
            unique.values(),
            key=lambda item: (-item.score, item.label, str(item.id)),
        )
        return tuple(ordered[: request.limit])

    async def project(self, document: Document, version: DocumentVersion) -> None:
        self._projections[version.id] = SearchTextProjector.project(version.blocks)

    def projection_of(self, version: DocumentVersion) -> SearchProjection:
        """The stored projection of ``version``, or one computed now."""
        stored = self._projections.get(version.id)
        return stored if stored is not None else SearchTextProjector.project(version.blocks)

    def scoped_versions(
        self,
        document_id: UUID,
        detail: DocumentDetail,
        request: SearchRequest,
    ) -> tuple[DocumentVersion, ...]:
        """The versions the request may read for one document."""
        known = self._versions.get(document_id, {})
        if request.scope is SearchScope.VERSION:
            version = known.get(request.version_id) if request.version_id else None
            return (version,) if version is not None else ()
        if request.scope is SearchScope.PUBLISHED:
            return tuple(
                known[version_id]
                for version_id in self._published.get(document_id, ())
                if version_id in known
            )
        return (detail.head,) if detail.head is not None else ()

    def passes(
        self,
        document: Document,
        version: DocumentVersion,
        filters: SearchFilters,
    ) -> bool:
        """The in-memory twin of the SQL filter conditions."""
        if filters.locales and document.locale.root not in filters.locales_as_tags():
            return False
        if filters.collection_ids and document.collection_id not in set(filters.collection_ids):
            return False
        if filters.tag_ids:
            known = set(self._tag_ids.get(document.id, ()))
            if not known & set(filters.tag_ids):
                return False
        if filters.block_types:
            present = {getattr(block, "type", "") for block in version.blocks.walk()}
            if not present & set(filters.block_type_values()):
                return False
        if filters.status and document.status not in filters.status:
            return False
        if filters.updated_after is not None and document.updated_at < filters.updated_after:
            return False
        if filters.updated_before is not None and document.updated_at > filters.updated_before:
            return False
        return True

    @classmethod
    def ordered(
        cls,
        candidates: Sequence[SearchCandidate],
        sort: SearchSort,
    ) -> list[SearchCandidate]:
        """The page order; every key ends in the document id for stability."""
        if sort is SearchSort.RECENT:
            return sorted(
                candidates,
                key=lambda item: (
                    -item.document.updated_at.timestamp(),
                    -item.score,
                    str(item.document.document_id),
                ),
            )
        if sort is SearchSort.TITLE:
            return sorted(
                candidates,
                key=lambda item: (
                    item.document.title.casefold(),
                    -item.score,
                    str(item.document.document_id),
                ),
            )
        return sorted(
            candidates,
            key=lambda item: (
                -item.score,
                -item.document.updated_at.timestamp(),
                str(item.document.document_id),
            ),
        )
