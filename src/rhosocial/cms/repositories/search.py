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

from rhosocial.activerecord.backend.expression import (
    AnyPredicate,
    ComparisonPredicate,
    ConcatenationOperation,
    CTEClause,
    ExistsPredicate,
    GroupByHavingClause,
    InsertStatement,
    IsNullPredicate,
    JoinClause,
    LimitOffsetClause,
    LogicalPredicate,
    NamedRelationRef,
    OrderByClause,
    ParenthesizedExpression,
    QueryStatement,
    SelectSource,
    SetOperation,
    Subquery,
    TableFunctionExpression,
    WithStatement,
)
from rhosocial.activerecord.backend.expression.column_types.column import Column
from rhosocial.activerecord.backend.expression.functions.cast_expression import (
    CastExpression,
)
from rhosocial.activerecord.backend.expression.functions.function_call import FunctionCall
from rhosocial.activerecord.backend.expression.objects.relation import Table
from rhosocial.activerecord.backend.expression.types import UUIDType
from rhosocial.activerecord.backend.expression.types.array import ArrayType
from rhosocial.activerecord.backend.expression.types.datetime_ import TimestampTzType
from rhosocial.activerecord.backend.expression.types.integer import IntegerType
from rhosocial.activerecord.backend.expression.types.numeric import RealType
from rhosocial.activerecord.backend.expression.types.string import TextType
from rhosocial.activerecord.backend.expression.value_types.parameter import Parameter
from rhosocial.activerecord.backend.impl.postgres.expression.types import (
    PostgresRegconfigType,
)
from rhosocial.activerecord.backend.impl.postgres.functions.array import unnest
from rhosocial.activerecord.backend.impl.postgres.functions.json import (
    jsonb_array_elements_text,
    jsonb_get,
    jsonb_get_text,
    jsonb_path_exists,
)
from rhosocial.activerecord.backend.impl.postgres.functions.pg_trgm import word_similarity
from rhosocial.activerecord.backend.impl.postgres.functions.pgroonga import (
    pgroonga_query,
    pgroonga_score,
    pgroonga_snippet_html,
)
from rhosocial.activerecord.backend.impl.postgres.functions.text_search import (
    to_tsvector,
    ts_headline,
    ts_matches,
    ts_rank_cd,
    tsvector_setweight,
    websearch_to_tsquery,
)

from ..domain import (
    SEARCH_EXTRACTOR_VERSION,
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
    TechnicalProjector,
    Viewer,
)
from ..models import DocumentSearchModel
from ..storage import ConnectionSource
from .absent_insert import AbsentInsert, ModelProbe
from .documents import DocumentDetail

__all__ = [
    "ActiveRecordSearchRepository",
    "InMemorySearchRepository",
    "LexicalSearchQuery",
    "ProjectionQuery",
    "SearchRepository",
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
    """Builds one lexical search as an expression tree.

    The shape is the design's: a ``visible`` CTE (head/version/published join,
    audience predicate, structured filters), one tsquery per distinct
    configuration so the GIN index sees a constant operand, a weighted
    ``ts_rank_cd(..., 32)`` rank, the CJK bigram query folded into the same
    tsquery, and ``ts_headline`` for the snippet.

    Every table, function and value is a node of the expression layer; this
    class assembles no statement text.
    """

    HEADLINE_OPTIONS = "StartSel=<mark>, StopSel=</mark>, MaxWords=25, MinWords=8, MaxFragments=1"

    def __init__(
        self,
        dialect: Any,
        request: SearchRequest,
        viewer: Viewer,
        schema: str | None = None,
        *,
        pgroonga: bool = False,
    ) -> None:
        self._request = request
        self._viewer = viewer
        self._dialect = dialect
        self._schema = schema
        self._pgroonga = pgroonga

    def to_sql(self) -> Any:
        """Render this query: the dialect is a property of the tree, no argument."""
        return self.build(
            self._dialect,
            self._request,
            self._viewer,
            self._schema,
            pgroonga=self._pgroonga,
        ).to_sql()

    @classmethod
    def build(
        cls,
        dialect: Any,
        request: SearchRequest,
        viewer: Viewer,
        schema: str | None = None,
        *,
        pgroonga: bool = False,
    ) -> Any:
        """The ``WITH ... SELECT`` statement of one request."""
        ctes = []
        if pgroonga:
            ctes.append(
                CTEClause(
                    dialect,
                    name="matched",
                    query=cls.matched_query(dialect, request, schema),
                )
            )
        ctes.append(
            CTEClause(
                dialect,
                name="visible",
                query=cls.visible_query(dialect, request, viewer, schema, pgroonga=pgroonga),
            )
        )
        if not pgroonga:
            ctes.extend(
                [
                    CTEClause(dialect, name="langs", query=cls.langs_query(dialect, request)),
                    CTEClause(dialect, name="q", query=cls.q_query(dialect, request, schema)),
                    CTEClause(dialect, name="lex", query=cls.lex_query(dialect)),
                ]
            )
        ctes.append(
            CTEClause(dialect, name="scored", query=cls.scored_query(dialect, pgroonga=pgroonga))
        )
        return WithStatement(
            dialect,
            ctes=ctes,
            query=cls.final_query(dialect, request, pgroonga=pgroonga, schema=schema),
        )

    @classmethod
    def source(
        cls,
        dialect: Any,
        name: str,
        schema: str | None = None,
        alias: str | None = None,
    ) -> Any:
        """One table (or CTE) as a FROM source; schema-qualified when given."""
        return NamedRelationRef(dialect, Table(dialect, name, schema_name=schema), alias=alias)

    @classmethod
    def text_array(cls, dialect: Any, values: Any) -> Any:
        """A bound sequence as ``%s::text[]``."""
        return CastExpression(
            dialect,
            Parameter(dialect, list(values)),
            ArrayType(dialect, element_type=TextType(dialect)),
        )

    @classmethod
    def visible_query(
        cls,
        dialect: Any,
        request: SearchRequest,
        viewer: Viewer,
        schema: str | None,
        *,
        pgroonga: bool = False,
    ) -> Any:
        """The projection rows this caller may read, narrowed by the request."""
        base = (
            cls.source(dialect, "matched", None, "s")
            if pgroonga
            else cls.source(dialect, "document_search", schema, "s")
        )
        joined = JoinClause(
            dialect,
            left_table=base,
            right_table=cls.source(dialect, "documents", schema, "d"),
            join_type="INNER JOIN",
            condition=ComparisonPredicate(
                dialect, "=", Column(dialect, "id", "d"), Column(dialect, "document_id", "s")
            ),
        )
        joined = JoinClause(
            dialect,
            left_table=joined,
            right_table=cls.source(dialect, "document_versions", schema, "v"),
            join_type="INNER JOIN",
            condition=ComparisonPredicate(
                dialect, "=", Column(dialect, "id", "v"), Column(dialect, "version_id", "s")
            ),
        )
        conditions = [IsNullPredicate(dialect, Column(dialect, "deleted_at", "d"))]
        if request.scope is SearchScope.VERSION:
            conditions.append(
                ComparisonPredicate(
                    dialect,
                    "=",
                    Column(dialect, "version_id", "s"),
                    Parameter(dialect, request.version_id),
                )
            )
        else:
            conditions.append(
                ComparisonPredicate(
                    dialect,
                    "=",
                    Column(dialect, "head_version_id", "d"),
                    Column(dialect, "version_id", "s"),
                )
            )
        if request.scope is SearchScope.PUBLISHED:
            joined = JoinClause(
                dialect,
                left_table=joined,
                right_table=cls.source(dialect, "publications", schema, "pub"),
                join_type="INNER JOIN",
                condition=LogicalPredicate(
                    dialect,
                    "AND",
                    ComparisonPredicate(
                        dialect,
                        "=",
                        Column(dialect, "document_id", "pub"),
                        Column(dialect, "id", "d"),
                    ),
                    ComparisonPredicate(
                        dialect,
                        "=",
                        Column(dialect, "version_id", "pub"),
                        Column(dialect, "version_id", "s"),
                    ),
                    ComparisonPredicate(
                        dialect, "=", Column(dialect, "active", "pub"), Parameter(dialect, True)
                    ),
                    AnyPredicate(
                        dialect,
                        Column(dialect, "channel", "pub"),
                        "=",
                        cls.text_array(dialect, request.filters.channels or ("web",)),
                    ),
                ),
            )
        conditions.append(VisibilityPredicate.of(dialect, "d", viewer))
        conditions.extend(cls.filter_conditions(dialect, request.filters, schema))
        select = [
            Column(dialect, "version_id", "s"),
            Column(dialect, "document_id", "s"),
            Column(dialect, "locale", "s"),
            Column(dialect, "lang", "s"),
            Column(dialect, "title", "s"),
            Column(dialect, "body", "s"),
        ]
        if pgroonga:
            select.extend(
                [
                    Column(dialect, "rank_score", "s"),
                    Column(dialect, "headline", "s"),
                ]
            )
        else:
            select.append(Column(dialect, "tsv", "s"))
        return QueryStatement(
            dialect,
            select=select,
            from_=joined,
            where=LogicalPredicate(dialect, "AND", *conditions),
        )

    @classmethod
    def matched_query(
        cls,
        dialect: Any,
        request: SearchRequest,
        schema: str | None,
    ) -> Any:
        """The rows the tokenising index matches, scored on the scan.

        The CTE reads one table and only the pgroonga predicate, so the planner
        takes the index and ``pgroonga_score`` has a value; visibility and the
        structured filters then narrow this set without touching its scan.
        """
        return QueryStatement(
            dialect,
            select=[
                Column(dialect, "version_id", "s"),
                Column(dialect, "document_id", "s"),
                Column(dialect, "locale", "s"),
                Column(dialect, "lang", "s"),
                Column(dialect, "title", "s"),
                Column(dialect, "body", "s"),
                pgroonga_score(dialect).as_("rank_score"),
                cls.pgroonga_headline(dialect, request).as_("headline"),
            ],
            from_=cls.source(dialect, "document_search", schema, "s"),
            where=cls.pgroonga_predicate(dialect, request),
        )

    @classmethod
    def pgroonga_predicate(cls, dialect: Any, request: SearchRequest) -> Any:
        """The one typed query over the combined, field-weighted text.

        The weights are repeated into ``index_text`` at projection time, so
        this is a single pgroonga operator over a single column. That keeps
        the statement expressible with the backend's typed pgroonga factory
        and lets ``pgroonga_score`` score the one index scan; a nine-way OR
        of weighted conditions cannot be scored once the planner falls back
        to a sequential scan on a small table.
        """
        return pgroonga_query(dialect, Column(dialect, "index_text", "s"), request.text)

    @classmethod
    def pgroonga_headline(cls, dialect: Any, request: SearchRequest) -> Any:
        """The bounded snippet with pgroonga's own keyword marks.

        The width is the third server parameter; the factory states it by name
        (``width => 200``), so the call does not rely on positional order.
        """
        return pgroonga_snippet_html(
            dialect,
            ConcatenationOperation(
                dialect,
                ConcatenationOperation(
                    dialect, Column(dialect, "title", "s"), Parameter(dialect, " ")
                ),
                Column(dialect, "body", "s"),
            ),
            [request.text],
            width=200,
        )

    @classmethod
    def langs_query(cls, dialect: Any, request: SearchRequest) -> Any:
        """One row per distinct text-search configuration of the locales."""
        languages = SearchLanguage.for_locales(request.filters.locales)
        return QueryStatement(
            dialect,
            select=[
                CastExpression(
                    dialect,
                    unnest(
                        dialect,
                        CastExpression(
                            dialect,
                            Parameter(dialect, list(languages)),
                            ArrayType(dialect, element_type=TextType(dialect)),
                        ),
                    ),
                    PostgresRegconfigType(dialect),
                ).as_("lang")
            ],
        )

    @classmethod
    def q_query(
        cls,
        dialect: Any,
        request: SearchRequest,
        schema: str | None = None,
    ) -> Any:
        """The parsed tsquery per configuration, with the bigrams OR'd in."""
        query = websearch_to_tsquery(
            dialect, Parameter(dialect, request.text), config=Column(dialect, "lang", "l")
        )
        if CjkBigrams.present(request.text):
            # A Han/Kana/Hangul query has no lexeme the ``simple`` parser can
            # match, so the character bigrams are the only signal it carries.
            query = ConcatenationOperation(
                dialect,
                query,
                FunctionCall(
                    dialect,
                    "search_cjk_query",
                    Parameter(dialect, request.text),
                    schema_name=schema,
                ),
            )
        return QueryStatement(
            dialect,
            select=[
                Column(dialect, "lang", "l"),
                query.as_("ts"),
            ],
            from_=cls.source(dialect, "langs", None, "l"),
        )

    @classmethod
    def lex_query(cls, dialect: Any) -> Any:
        """The weighted lexical rank per version, joined to its tsquery."""
        visible = cls.source(dialect, "visible", None, "v")
        query = cls.source(dialect, "q", None, "q")
        return QueryStatement(
            dialect,
            select=[
                Column(dialect, "document_id", "v"),
                Column(dialect, "version_id", "v"),
                Column(dialect, "title", "v"),
                Column(dialect, "body", "v"),
                Column(dialect, "locale", "v"),
                Column(dialect, "lang", "v"),
                FunctionCall(
                    dialect,
                    "MAX",
                    ts_rank_cd(
                        dialect,
                        Column(dialect, "tsv", "v"),
                        Column(dialect, "ts", "q"),
                        normalization=32,
                    ),
                    is_aggregate=True,
                ).as_("lexical"),
            ],
            from_=JoinClause(
                dialect,
                left_table=visible,
                right_table=query,
                join_type="INNER JOIN",
                condition=ComparisonPredicate(
                    dialect, "=", Column(dialect, "lang", "q"), Column(dialect, "lang", "v")
                ),
            ),
            where=ts_matches(dialect, Column(dialect, "tsv", "v"), Column(dialect, "ts", "q")),
            group_by_having=GroupByHavingClause(
                dialect,
                group_by=[
                    Column(dialect, "document_id", "v"),
                    Column(dialect, "version_id", "v"),
                    Column(dialect, "title", "v"),
                    Column(dialect, "body", "v"),
                    Column(dialect, "locale", "v"),
                    Column(dialect, "lang", "v"),
                ],
            ),
        )

    @classmethod
    def scored_query(cls, dialect: Any, *, pgroonga: bool = False) -> Any:
        """The rank of each version, named for the page projection."""
        if pgroonga:
            return QueryStatement(
                dialect,
                select=[
                    Column(dialect, "document_id", "v"),
                    Column(dialect, "version_id", "v"),
                    Column(dialect, "title", "v"),
                    Column(dialect, "body", "v"),
                    Column(dialect, "locale", "v"),
                    Column(dialect, "lang", "v"),
                    Column(dialect, "rank_score", "v"),
                    Column(dialect, "headline", "v"),
                ],
                from_=cls.source(dialect, "visible", None, "v"),
            )
        return QueryStatement(
            dialect,
            select=[
                Column(dialect, "document_id", "l"),
                Column(dialect, "version_id", "l"),
                Column(dialect, "title", "l"),
                Column(dialect, "body", "l"),
                Column(dialect, "locale", "l"),
                Column(dialect, "lang", "l"),
                Column(dialect, "lexical", "l").as_("rank_score"),
            ],
            from_=cls.source(dialect, "lex", None, "l"),
        )

    @classmethod
    def final_query(
        cls,
        dialect: Any,
        request: SearchRequest,
        *,
        pgroonga: bool = False,
        schema: str | None,
    ) -> Any:
        """The projection of the page, with the headline and the document fields."""
        if pgroonga:
            headline = Column(dialect, "headline", "sc")
        else:
            headline = ts_headline(
                dialect,
                FunctionCall(
                    dialect,
                    "concat_ws",
                    Parameter(dialect, " "),
                    Column(dialect, "title", "sc"),
                    Column(dialect, "body", "sc"),
                ),
                websearch_to_tsquery(
                    dialect,
                    Parameter(dialect, request.text),
                    config=Column(dialect, "lang", "sc"),
                ),
                config=Column(dialect, "lang", "sc"),
                options=cls.HEADLINE_OPTIONS,
            ).as_("headline")
        return QueryStatement(
            dialect,
            select=[
                Column(dialect, "document_id", "sc"),
                Column(dialect, "version_id", "sc"),
                Column(dialect, "title", "sc"),
                Column(dialect, "locale", "sc"),
                Column(dialect, "rank_score", "sc"),
                headline,
                Column(dialect, "slug", "d"),
                Column(dialect, "updated_at", "d"),
                Column(dialect, "collection_id", "d"),
                Column(dialect, "tags", "d"),
                Column(dialect, "status", "d"),
            ],
            from_=JoinClause(
                dialect,
                left_table=cls.source(dialect, "scored", None, "sc"),
                right_table=cls.source(dialect, "documents", schema, "d"),
                join_type="INNER JOIN",
                condition=ComparisonPredicate(
                    dialect, "=", Column(dialect, "id", "d"), Column(dialect, "document_id", "sc")
                ),
            ),
            order_by=cls.order(dialect, request.filters.sort),
            limit_offset=LimitOffsetClause(
                dialect,
                limit=Parameter(dialect, request.limit + 1),
                offset=Parameter(dialect, request.offset) if request.offset else None,
            ),
        )

    @classmethod
    def filter_conditions(
        cls,
        dialect: Any,
        filters: SearchFilters,
        schema: str | None,
    ) -> list[Any]:
        """The structured filters, each as a bound predicate."""
        conditions: list[Any] = []
        if filters.locales:
            conditions.append(
                AnyPredicate(
                    dialect,
                    Column(dialect, "locale", "d"),
                    "=",
                    cls.text_array(dialect, filters.locales_as_tags()),
                )
            )
        if filters.collection_ids:
            conditions.append(
                AnyPredicate(
                    dialect,
                    Column(dialect, "collection_id", "d"),
                    "=",
                    CastExpression(
                        dialect,
                        Parameter(dialect, list(filters.collection_ids)),
                        ArrayType(dialect, element_type=UUIDType(dialect)),
                    ),
                )
            )
        if filters.tag_ids:
            conditions.append(
                ExistsPredicate(
                    dialect,
                    Subquery(
                        dialect,
                        QueryStatement(
                            dialect,
                            select=[Parameter(dialect, 1)],
                            from_=cls.source(dialect, "document_tags", schema, "dt"),
                            where=LogicalPredicate(
                                dialect,
                                "AND",
                                ComparisonPredicate(
                                    dialect,
                                    "=",
                                    Column(dialect, "document_id", "dt"),
                                    Column(dialect, "id", "d"),
                                ),
                                AnyPredicate(
                                    dialect,
                                    Column(dialect, "tag_id", "dt"),
                                    "=",
                                    CastExpression(
                                        dialect,
                                        Parameter(dialect, list(filters.tag_ids)),
                                        ArrayType(dialect, element_type=UUIDType(dialect)),
                                    ),
                                ),
                            ),
                        ),
                    ),
                )
            )
        if filters.block_types:
            conditions.append(cls.block_type_predicate(dialect, filters))
        if filters.status:
            conditions.append(
                AnyPredicate(
                    dialect,
                    Column(dialect, "status", "d"),
                    "=",
                    cls.text_array(dialect, filters.statuses_as_values()),
                )
            )
        if filters.updated_after is not None:
            conditions.append(
                ComparisonPredicate(
                    dialect,
                    ">=",
                    Column(dialect, "updated_at", "d"),
                    Parameter(dialect, filters.updated_after),
                )
            )
        if filters.updated_before is not None:
            conditions.append(
                ComparisonPredicate(
                    dialect,
                    "<=",
                    Column(dialect, "updated_at", "d"),
                    Parameter(dialect, filters.updated_before),
                )
            )
        return conditions

    @classmethod
    def block_type_predicate(cls, dialect: Any, filters: SearchFilters) -> Any:
        """A predicate matching any requested block type anywhere in the tree.

        One ``jsonb_path_exists`` per type: the type value is bound (as the
        path's ``$kind`` variable, in the variables object), so a filter never
        becomes SQL text. ``$.**.type`` is the recursive walk the design warns
        to use only where duplicate matches are harmless -- existence is
        exactly that case.
        """
        alternatives = [
            jsonb_path_exists(
                dialect,
                Column(dialect, "blocks", "v"),
                "$.**.type ? (@ == $kind)",
                {"kind": kind.value},
            )
            for kind in filters.block_types
        ]
        return LogicalPredicate(dialect, "OR", *alternatives)

    @classmethod
    def order(cls, dialect: Any, sort: SearchSort) -> Any:
        """The stable order of the page, always ending in the document id."""
        if sort is SearchSort.RECENT:
            expressions = [
                (Column(dialect, "updated_at", "d"), "DESC"),
                (Column(dialect, "rank_score", "sc"), "DESC"),
                (Column(dialect, "document_id", "sc"), "ASC"),
            ]
        elif sort is SearchSort.TITLE:
            expressions = [
                (Column(dialect, "title", "d"), "ASC"),
                (Column(dialect, "rank_score", "sc"), "DESC"),
                (Column(dialect, "document_id", "sc"), "ASC"),
            ]
        else:
            expressions = [
                (Column(dialect, "rank_score", "sc"), "DESC"),
                (Column(dialect, "updated_at", "d"), "DESC"),
                (Column(dialect, "document_id", "sc"), "ASC"),
            ]
        return OrderByClause(dialect, expressions=expressions)


class ProjectionQuery:
    """The insert of a projection row, as one statement.

    The live path is application-side; this is the derivable backfill the
    design keeps for history and for a changed extractor. The text comes from
    the Python projector, the vectors are computed by the database (the same
    functions the projection reads), and a version that already has a row is
    left alone -- :meth:`ActiveRecordSearchRepository.project_in` probes the key
    before running this statement, so nothing here depends on the server
    resolving a duplicate.
    """

    COLUMNS = (
        "version_id",
        "document_id",
        "locale",
        "lang",
        "title",
        "summary",
        "body",
        "index_text",
        "tags",
        "headings",
        "diagram",
        "formula",
        "chemistry",
        "code",
        "code_languages",
        "tsv",
        "block_count",
        "extractor_version",
        "created_at",
    )

    def __init__(
        self,
        dialect: Any,
        document: Document,
        version: DocumentVersion,
        *,
        extractor_version: int,
        schema: str | None = None,
    ) -> None:
        self._document = document
        self._version = version
        self._extractor_version = extractor_version
        self._dialect = dialect
        self._schema = schema

    def to_sql(self) -> Any:
        """Render this insert: the dialect is a property of the tree, no argument."""
        return self.build(
            self._dialect,
            self._document,
            self._version,
            extractor_version=self._extractor_version,
            schema=self._schema,
        ).to_sql()

    @classmethod
    def build(
        cls,
        dialect: Any,
        document: Document,
        version: DocumentVersion,
        *,
        extractor_version: int,
        schema: str | None = None,
    ) -> Any:
        """The insert expression for one (document, version) pair."""
        return InsertStatement(
            dialect,
            into=Table(dialect, "document_search", schema_name=schema),
            columns=list(cls.COLUMNS),
            source=SelectSource(
                dialect,
                QueryStatement(
                    dialect,
                    select=cls.values(dialect, document, version, extractor_version, schema),
                ),
            ),
        )

    @classmethod
    def values(
        cls,
        dialect: Any,
        document: Document,
        version: DocumentVersion,
        extractor_version: int,
        schema: str | None,
    ) -> list[Any]:
        """The projected values, in column order.

        ``index_text`` repeats each field by its rank weight, which the
        projection's pgroonga condition reads as the field's contribution.
        """
        projection = SearchTextProjector.project(version.blocks)
        technical = TechnicalProjector.project(version.blocks)
        locale = document.locale.root

        def lang() -> Any:
            # The locale is a bound parameter, and a bare parameter reaches the
            # function as ``unknown``; Postgres cannot resolve the overload
            # from that, so the cast names the argument's type.
            return FunctionCall(
                dialect,
                "search_lang",
                CastExpression(dialect, Parameter(dialect, locale), TextType(dialect)),
                schema_name=schema,
            )

        def weighted(text: Any, weight: str) -> Any:
            return tsvector_setweight(dialect, to_tsvector(dialect, text, config=lang()), weight)

        def cjk_weighted(text: Any, weight: str) -> Any:
            return tsvector_setweight(
                dialect,
                FunctionCall(dialect, "search_cjk", text, schema_name=schema),
                weight,
            )

        summary = FunctionCall(
            dialect, "COALESCE", Parameter(dialect, version.summary or ""), Parameter(dialect, "")
        )
        tsv = ConcatenationOperation(
            dialect,
            ConcatenationOperation(
                dialect,
                ConcatenationOperation(
                    dialect,
                    weighted(Parameter(dialect, version.title), "A"),
                    weighted(summary, "B"),
                ),
                weighted(Parameter(dialect, projection.body), "C"),
            ),
            ConcatenationOperation(
                dialect,
                ConcatenationOperation(
                    dialect,
                    cjk_weighted(Parameter(dialect, version.title), "A"),
                    cjk_weighted(summary, "B"),
                ),
                cjk_weighted(Parameter(dialect, projection.body), "C"),
            ),
        )
        return [
            Parameter(dialect, version.id),
            Parameter(dialect, document.id),
            Parameter(dialect, locale),
            lang(),
            Parameter(dialect, version.title),
            Parameter(dialect, version.summary or ""),
            Parameter(dialect, projection.body),
            Parameter(
                dialect,
                SearchTextProjector.weighted_index_text(
                    {
                        "title": version.title,
                        "tags": " ".join(document.tags),
                        "headings": technical.headings,
                        "diagram": technical.diagram,
                        "summary": version.summary or "",
                        "body": projection.body,
                        "formula": technical.formula,
                        "chemistry": technical.chemistry,
                        "code": technical.code,
                    }
                ),
            ),
            Parameter(dialect, " ".join(document.tags)),
            Parameter(dialect, technical.headings),
            Parameter(dialect, technical.diagram),
            Parameter(dialect, technical.formula),
            Parameter(dialect, technical.chemistry),
            Parameter(dialect, technical.code),
            Parameter(dialect, " ".join(technical.code_languages)),
            tsv,
            Parameter(dialect, projection.block_count),
            Parameter(dialect, extractor_version),
            FunctionCall(dialect, "now"),
        ]


class SuggestionQuery:
    """Builds title/tag completion as an expression tree.

    The prefix branches use the btree range (``lower(x) >= q AND lower(x) <
    q || U+10FFFF``); the fuzzy branches are only emitted when the operator
    installed ``pg_trgm`` (the caller probes ``to_regprocedure``). Without it,
    completion degrades to prefix matching, never fails.
    """

    FUZZY_TITLE_THRESHOLD = 0.5
    FUZZY_TAG_THRESHOLD = 0.3

    def __init__(
        self,
        dialect: Any,
        request: SearchSuggestRequest,
        viewer: Viewer,
        *,
        trigram: bool,
        schema: str | None = None,
    ) -> None:
        self._request = request
        self._viewer = viewer
        self._dialect = dialect
        self._trigram = trigram
        self._schema = schema

    def to_sql(self) -> Any:
        """Render this completion query: the dialect is a property of the tree."""
        return self.build(
            self._dialect,
            self._request,
            self._viewer,
            trigram=self._trigram,
            schema=self._schema,
        ).to_sql()

    @classmethod
    def build(
        cls,
        dialect: Any,
        request: SearchSuggestRequest,
        viewer: Viewer,
        *,
        trigram: bool,
        schema: str | None = None,
    ) -> Any:
        """The completion query expression for one caller."""
        branches: list[Any] = []
        if request.wants(SearchSuggestionKind.TITLE):
            branches.append(cls.title_prefix(dialect, request, viewer, schema))
            if trigram:
                branches.append(cls.title_fuzzy(dialect, request, viewer, schema))
        if request.wants(SearchSuggestionKind.TAG):
            branches.append(cls.tag_prefix(dialect, request, schema))
            if trigram:
                branches.append(cls.tag_fuzzy(dialect, request, schema))
        return cls.outer(dialect, request, cls.union(dialect, branches))

    @classmethod
    def union(cls, dialect: Any, branches: list[Any]) -> Any:
        """The branches as one ``UNION ALL`` chain."""
        combined = branches[0]
        for branch in branches[1:]:
            combined = SetOperation(dialect, left=combined, right=branch, op="union_all")
        return combined

    @classmethod
    def outer(cls, dialect: Any, request: SearchSuggestRequest, inner: Any) -> Any:
        """The stable order and the page limit around the union."""
        return QueryStatement(
            dialect,
            select=[
                Column(dialect, "id"),
                Column(dialect, "label"),
                Column(dialect, "kind"),
                Column(dialect, "score"),
            ],
            from_=Subquery(dialect, inner, alias="suggestions"),
            order_by=OrderByClause(
                dialect,
                expressions=[
                    (Column(dialect, "bucket"), "ASC"),
                    (Column(dialect, "score"), "DESC"),
                    (Column(dialect, "label"), "ASC"),
                ],
            ),
            limit_offset=LimitOffsetClause(dialect, limit=Parameter(dialect, request.limit)),
        )

    @classmethod
    def source(
        cls,
        dialect: Any,
        name: str,
        schema: str | None,
        alias: str,
    ) -> Any:
        """One table as a FROM source, schema-qualified when given."""
        return NamedRelationRef(dialect, Table(dialect, name, schema_name=schema), alias=alias)

    @classmethod
    def branch(
        cls,
        dialect: Any,
        *,
        source: Any,
        label: Any,
        kind: str,
        score: Any,
        bucket: int,
        where: Any,
    ) -> Any:
        """One completion branch with the shared projection."""
        return QueryStatement(
            dialect,
            select=[
                Column(dialect, "id").as_("id"),
                label.as_("label"),
                CastExpression(dialect, Parameter(dialect, kind), TextType(dialect)).as_("kind"),
                score.as_("score"),
                CastExpression(dialect, Parameter(dialect, bucket), IntegerType(dialect)).as_(
                    "bucket"
                ),
            ],
            from_=source,
            where=where,
        )

    @classmethod
    def title_prefix(
        cls,
        dialect: Any,
        request: SearchSuggestRequest,
        viewer: Viewer,
        schema: str | None,
    ) -> Any:
        """The btree range over ``lower(title)``, visibility included."""
        prefix = FunctionCall(dialect, "lower", Column(dialect, "title", "d"))
        return cls.branch(
            dialect,
            source=cls.source(dialect, "documents", schema, "d"),
            label=Column(dialect, "title", "d"),
            kind="title",
            score=CastExpression(dialect, Parameter(dialect, 1.0), RealType(dialect)),
            bucket=0,
            where=LogicalPredicate(
                dialect,
                "AND",
                IsNullPredicate(dialect, Column(dialect, "deleted_at", "d")),
                ComparisonPredicate(
                    dialect, ">=", prefix, Parameter(dialect, request.prefix.casefold())
                ),
                ComparisonPredicate(
                    dialect,
                    "<",
                    prefix,
                    Parameter(dialect, request.prefix.casefold() + chr(0x10FFFF)),
                ),
                VisibilityPredicate.of(dialect, "d", viewer),
            ),
        )

    @classmethod
    def title_fuzzy(
        cls,
        dialect: Any,
        request: SearchSuggestRequest,
        viewer: Viewer,
        schema: str | None,
    ) -> Any:
        """Trigram word similarity over ``lower(title)``, capped."""
        similarity = word_similarity(
            dialect,
            Parameter(dialect, request.prefix.casefold()),
            FunctionCall(dialect, "lower", Column(dialect, "title", "d")),
        )
        return cls.branch(
            dialect,
            source=cls.source(dialect, "documents", schema, "d"),
            label=Column(dialect, "title", "d"),
            kind="title",
            score=similarity,
            bucket=1,
            where=LogicalPredicate(
                dialect,
                "AND",
                IsNullPredicate(dialect, Column(dialect, "deleted_at", "d")),
                ComparisonPredicate(
                    dialect,
                    ">=",
                    similarity,
                    Parameter(dialect, cls.FUZZY_TITLE_THRESHOLD),
                ),
                VisibilityPredicate.of(dialect, "d", viewer),
            ),
        )

    @classmethod
    def tag_prefix(cls, dialect: Any, request: SearchSuggestRequest, schema: str | None) -> Any:
        """The btree range over ``lower(tags.name)``."""
        prefix = FunctionCall(dialect, "lower", Column(dialect, "name", "t"))
        return cls.branch(
            dialect,
            source=cls.source(dialect, "tags", schema, "t"),
            label=Column(dialect, "name", "t"),
            kind="tag",
            score=CastExpression(dialect, Parameter(dialect, 1.0), RealType(dialect)),
            bucket=2,
            where=LogicalPredicate(
                dialect,
                "AND",
                ComparisonPredicate(
                    dialect, ">=", prefix, Parameter(dialect, request.prefix.casefold())
                ),
                ComparisonPredicate(
                    dialect,
                    "<",
                    prefix,
                    Parameter(dialect, request.prefix.casefold() + chr(0x10FFFF)),
                ),
            ),
        )

    @classmethod
    def tag_fuzzy(cls, dialect: Any, request: SearchSuggestRequest, schema: str | None) -> Any:
        """Trigram similarity over ``lower(tags.name)``, capped at 20."""
        similarity = word_similarity(
            dialect,
            Parameter(dialect, request.prefix.casefold()),
            FunctionCall(dialect, "lower", Column(dialect, "name", "t")),
        )
        return cls.branch(
            dialect,
            source=cls.source(dialect, "tags", schema, "t"),
            label=Column(dialect, "name", "t"),
            kind="tag",
            score=similarity,
            bucket=3,
            where=ComparisonPredicate(
                dialect,
                ">=",
                similarity,
                Parameter(dialect, cls.FUZZY_TAG_THRESHOLD),
            ),
        )

    @classmethod
    def capped_limit(cls, dialect: Any, cap: int) -> Any:
        """``LEAST(%s, cap)``: the caller's limit never exceeds the cap."""
        return FunctionCall(dialect, "LEAST", Parameter(dialect, cap), Parameter(dialect, cap))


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
            pgroonga = await self.pgroonga_available(backend)
            query = LexicalSearchQuery(
                backend.dialect,
                request,
                viewer,
                backend.get_default_schema(),
                pgroonga=pgroonga,
            )
            sql, params = query.to_sql()
            result = await backend.execute(sql, params)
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
            query = SuggestionQuery(
                backend.dialect,
                request,
                viewer,
                trigram=available,
                schema=backend.get_default_schema(),
            )
            sql, params = query.to_sql()
            result = await backend.execute(sql, params)
        rows = cast(list[dict[str, Any]], result.data or [])
        return tuple(self.suggestion(row) for row in rows)

    async def project(self, document: Document, version: DocumentVersion) -> None:
        async with self._scope() as backend:
            await self.project_in(backend, document, version)

    async def project_in(
        self,
        backend: Any,
        document: Document,
        version: DocumentVersion,
    ) -> None:
        """Write one projection row through an existing backend.

        The version repository calls this inside its own transaction, so the
        projection is committed with the version it describes (or not at all).
        A version that already has a projection keeps the row it has: the key
        (``version_id``, the row's primary key) is probed first, and a
        projection that loses the race to a concurrent one reads the winner
        back instead of raising.
        """
        statement = ProjectionQuery(
            backend.dialect,
            document,
            version,
            extractor_version=SEARCH_EXTRACTOR_VERSION,
            schema=backend.get_default_schema(),
        )
        sql, params = statement.to_sql()
        probe = ModelProbe(DocumentSearchModel, version_id=version.id)
        await AbsentInsert(backend, probe).run(sql, params)

    @staticmethod
    async def pgroonga_available(backend: Any) -> bool:
        """Whether the tokenising extension is installed, probed per call."""
        probe = QueryStatement(
            backend.dialect,
            select=[
                FunctionCall(
                    backend.dialect,
                    "to_regprocedure",
                    Parameter(backend.dialect, "pgroonga_snippet_html(text,text[],integer)"),
                )
                .is_not_null()
                .as_("available")
            ],
        )
        sql, params = probe.to_sql()
        result = await backend.execute(sql, params)
        rows = cast(list[dict[str, Any]], result.data or [])
        return bool(rows and rows[0]["available"])

    @staticmethod
    async def trigram_available(backend: Any) -> bool:
        """Whether ``pg_trgm`` is installed, probed (never assumed) per call."""
        probe = QueryStatement(
            backend.dialect,
            select=[
                FunctionCall(
                    backend.dialect,
                    "to_regprocedure",
                    Parameter(backend.dialect, "word_similarity(text,text)"),
                )
                .is_not_null()
                .as_("available")
            ],
        )
        sql, params = probe.to_sql()
        result = await backend.execute(sql, params)
        rows = cast(list[dict[str, Any]], result.data or [])
        return bool(rows and rows[0].get("available"))

    @classmethod
    def candidate(cls, row: Mapping[str, Any]) -> SearchCandidate:
        """Map one SQL row into the domain candidate."""
        score = float(row.get("rank_score") or 0.0)
        raw = row.get("headline")
        # pgroonga's snippet function returns text[]; the page shows one fragment.
        if isinstance(raw, (list, tuple)):
            raw = raw[0] if raw else ""
        headline = (
            str(raw or "").replace('<span class="keyword">', "<mark>").replace("</span>", "</mark>")
        )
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
            headline=headline,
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

    async def project_in(
        self,
        backend: Any,
        document: Document,
        version: DocumentVersion,
    ) -> None:
        """The in-memory twin: there is no backend to write through."""
        await self.project(document, version)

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
