# tests/test_conflict_policy.py
"""Uniqueness is the transaction's job, never a statement's clause.

The CMS probes a natural key before it writes and lets the surrounding
transaction settle a race: a duplicate row is read back, not skipped by the
statement that would have inserted it. This guard keeps the vocabulary of a
row-skipping clause out of ``src``, where one statement could otherwise carry a
consistency rule the transaction no longer states.
"""

from __future__ import annotations

import re
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import pytest
from sqlite_support import SqliteEnvironment, SqliteStorage

from rhosocial.cms.domain.embeddings import EmbeddingJob, EmbeddingPart
from rhosocial.cms.models import DocumentSearchModel
from rhosocial.cms.repositories.absent_insert import AbsentInsert, ModelProbe
from rhosocial.cms.repositories.embeddings import ActiveRecordEmbeddingRepository

SRC = Path(__file__).resolve().parents[1] / "src" / "rhosocial" / "cms"

NOW = datetime(2026, 12, 30, 12, 0, tzinfo=UTC)

#: The outbox as SQLite sees it; the slice's tables do not include the vector
#: furniture, and this test needs only the unique target of the jobs.
OUTBOX_TABLE = """
CREATE TABLE IF NOT EXISTS search_embedding_job (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    document_id TEXT NOT NULL,
    version_id TEXT NOT NULL,
    block_id TEXT NOT NULL DEFAULT '',
    part INTEGER NOT NULL DEFAULT 0,
    state TEXT NOT NULL DEFAULT 'pending',
    attempts INTEGER NOT NULL DEFAULT 0,
    model TEXT,
    last_error TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT
)
"""

OUTBOX_TARGET_INDEX = """
CREATE UNIQUE INDEX IF NOT EXISTS ux_search_embedding_job_target
    ON search_embedding_job (version_id, block_id, part)
"""

#: The vocabulary no shipped module may carry. The bare token is too broad --
#: it sits inside incident names such as ``revision_conflict`` -- so the pattern
#: anchors on word boundaries.
CLAUSE = re.compile(r"\bon_conflict\b|\bon\s+conflict\b|\bonconflictclause\b", re.IGNORECASE)

#: Vendored third-party bundles are not this package's source; a minified library
#: may legitimately contain either word.
THIRD_PARTY = ("vendor",)


class ClauseScan:
    """Every line of every shipped file under ``src/rhosocial/cms``."""

    def __init__(self, path: Path = SRC) -> None:
        self._path = path

    def files(self) -> list[Path]:
        return [
            path
            for path in self._path.rglob("*")
            if path.is_file()
            and "__pycache__" not in path.parts
            and not any(part in THIRD_PARTY for part in path.parts)
        ]

    def offenders(self) -> list[str]:
        """Offending ``path:line: text`` entries, empty when the tree is clean."""
        found: list[str] = []
        for path in sorted(self.files()):
            try:
                text = path.read_text(encoding="utf-8-sig")
            except UnicodeDecodeError:  # a binary asset carries no SQL
                continue
            for number, line in enumerate(text.splitlines(), 1):
                if CLAUSE.search(line):
                    found.append(f"{path.relative_to(self._path)}:{number}: {line.strip()}")
        return found


class TestNoRowSkippingClause:
    """Guard: shipped source states uniqueness transactionally only."""

    def test_shipped_source_names_no_conflict_clause(self) -> None:
        assert ClauseScan().offenders() == []

    def test_the_guard_ignores_incident_names(self) -> None:
        # A revision conflict is an error code, not a clause: the pattern must
        # not fire on the domain vocabulary that shares the suffix.
        assert CLAUSE.search('code = "revision_conflict"') is None
        assert CLAUSE.search('"editing_session_conflict"') is None
        assert CLAUSE.search("on_conflict") is not None
        assert CLAUSE.search("ON  CONFLICT") is not None
        assert CLAUSE.search("onConflictClause") is not None


@pytest.fixture()
async def storage(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> AsyncIterator[SqliteStorage]:
    """One fresh SQLite CMS schema, plus the outbox table."""
    environment = SqliteEnvironment(tmp_path / "conflict_policy.sqlite3")
    environment.adapt(monkeypatch)
    prepared = await environment.prepare()
    try:
        await prepared.backend.execute(OUTBOX_TABLE)
        await prepared.backend.execute(OUTBOX_TARGET_INDEX)
        yield prepared
    finally:
        await environment.release()


class TestTransactionalInsertOverSqlite:
    """The mechanism as it runs: a real store, a repeated write."""

    async def test_a_repeated_enqueue_writes_one_outbox_row(self, storage: SqliteStorage) -> None:
        repository = ActiveRecordEmbeddingRepository(storage)
        document_id, version_id = uuid4(), uuid4()
        jobs = tuple(
            EmbeddingJob(
                document_id=document_id,
                version_id=version_id,
                part=part,
                created_at=NOW,
            )
            for part in (EmbeddingPart.TITLE, EmbeddingPart.BODY)
        )

        await repository.enqueue(jobs)
        await repository.enqueue(jobs)

        result = await storage.backend.execute('SELECT count(*) AS n FROM "search_embedding_job"')
        assert result.data[0]["n"] == len(jobs)

    async def test_the_projection_insert_reads_the_existing_row(
        self, storage: SqliteStorage
    ) -> None:
        backend = storage.backend
        version_id = uuid4()
        statement = (
            'INSERT INTO "document_search" ("version_id", "document_id", "locale",'
            ' "lang", "title", "summary", "body", "index_text", "tags", "headings",'
            ' "diagram", "formula", "chemistry", "code", "code_languages", "tsv",'
            ' "block_count", "extractor_version", "created_at")'
            " VALUES (?, ?, 'en', 'simple', ?, '', '', '', '', '', '', '', '', '', '', '',"
            " 0, 4, ?)"
        )
        params = (str(version_id), str(uuid4()), "First title", NOW.isoformat())

        probe = ModelProbe(DocumentSearchModel, version_id=version_id)
        assert await AbsentInsert(backend, probe).run(statement, params) is True
        assert (
            await AbsentInsert(backend, probe).run(
                statement, (params[0], params[1], "Second title", params[3])
            )
            is False
        )

        row = await DocumentSearchModel.find_one(version_id)
        assert row is not None
        assert row.title == "First title"
