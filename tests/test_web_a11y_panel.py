# tests/test_web_a11y_panel.py
"""The editor's accessibility panel and the publish gate on both surfaces.

Everything runs on SQLite and a fake browser identity. The publish paths are
the two real ones: the Web form (cookies + CSRF, typed by ``PublishForm``) and
the REST route the same action generates.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
from test_app_shell import Environments
from test_web_surface import CSRF_ALICE, WebShell, sqlite_shell

from rhosocial.cms.domain import BlockList, FindingCode, TableBlock
from rhosocial.cms.i18n import SUPPORTED_LOCALES, translations

LOCALES = Path(__file__).resolve().parent.parent / "src/rhosocial/cms/locales"

WARNING_TABLE = BlockList(root=(TableBlock(id="t1", header=(), rows=(("Alpha", "One"),)),))

FINDING_KEYS = (
    "web.a11y.finding_heading_level_skipped",
    "web.a11y.finding_heading_level_one_in_content",
    "web.a11y.finding_table_no_header",
    "web.a11y.finding_table_no_caption",
    "web.a11y.finding_audio_no_transcript",
    "web.a11y.finding_video_no_transcript",
    "web.a11y.finding_pdf_no_description",
)


class Seeded:
    """A document whose head version carries two table warnings."""

    @staticmethod
    async def create(shell: WebShell, client: httpx.AsyncClient) -> dict[str, Any]:
        response = await client.post(
            f"{shell.base}/api/v1/documents",
            json={
                "slug": f"a11y-{uuid4().hex[:8]}",
                "title": "Symbols",
                "blocks": [block.model_dump(mode="json") for block in WARNING_TABLE.blocks()],
            },
            headers=shell.bearer,
        )
        assert response.status_code == 201, response.text
        return response.json()


def block_gate_settings(tmp_path: Path) -> Any:
    return Environments.settings(tmp_path, CMS_ENABLE_WEB="1", CMS_A11Y_GATE="block")


class TestEditorPanel:
    async def test_the_panel_lists_both_table_warnings(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                created = await Seeded.create(shell, client)
                page = await client.get(
                    f"{shell.base}/edit/{created['document']['id']}?tab=a11y",
                    cookies=shell.cookies(),
                )
        assert page.status_code == 200
        assert 'id="panel-a11y"' in page.text
        assert 'data-finding-code="table_no_header"' in page.text
        assert 'data-finding-code="table_no_caption"' in page.text
        assert "block-t1" in page.text

    async def test_a_warn_deployment_shows_findings_without_a_gate_form(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with sqlite_shell(tmp_path, monkeypatch) as shell:
            async with shell.client() as client:
                created = await Seeded.create(shell, client)
                page = await client.get(
                    f"{shell.base}/edit/{created['document']['id']}?tab=a11y",
                    cookies=shell.cookies(),
                )
        assert page.status_code == 200
        assert "a11y-ack-form" not in page.text

    async def test_a_block_deployment_offers_one_reason_field_per_code(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        settings = block_gate_settings(tmp_path)
        async with sqlite_shell(tmp_path, monkeypatch, settings=settings) as shell:
            async with shell.client() as client:
                created = await Seeded.create(shell, client)
                page = await client.get(
                    f"{shell.base}/edit/{created['document']['id']}?tab=a11y",
                    cookies=shell.cookies(),
                )
        assert page.status_code == 200
        assert 'name="ack_table_no_header"' in page.text
        assert 'name="ack_table_no_caption"' in page.text
        assert f'value="{created["head"]["id"]}"' in page.text


class TestGateOnPublish:
    async def test_the_web_form_records_reasons_and_publishes(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        settings = block_gate_settings(tmp_path)
        async with sqlite_shell(tmp_path, monkeypatch, settings=settings) as shell:
            async with shell.client() as client:
                created = await Seeded.create(shell, client)
                document_id = created["document"]["id"]
                version_id = created["head"]["id"]
                response = await client.post(
                    f"{shell.base}/edit/{document_id}/publish",
                    data={
                        "csrf_token": CSRF_ALICE,
                        "version_id": version_id,
                        "ack_table_no_header": "The header repeats the caption",
                        "ack_table_no_caption": "Named in the prose above",
                    },
                    cookies=shell.cookies(),
                    follow_redirects=False,
                )
                recorded = await shell.container.repositories.accessibility_acks.recorded(
                    UUID(document_id), UUID(version_id)
                )
        assert response.status_code == 303, response.text
        assert "published=1" in response.headers["location"]
        assert {ack.code for ack in recorded} == {
            FindingCode.TABLE_NO_HEADER,
            FindingCode.TABLE_NO_CAPTION,
        }

    async def test_publishing_without_reasons_is_refused(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        settings = block_gate_settings(tmp_path)
        async with sqlite_shell(tmp_path, monkeypatch, settings=settings) as shell:
            async with shell.client() as client:
                created = await Seeded.create(shell, client)
                response = await client.post(
                    f"{shell.base}/edit/{created['document']['id']}/publish",
                    data={"csrf_token": CSRF_ALICE, "version_id": created["head"]["id"]},
                    cookies=shell.cookies(),
                    follow_redirects=False,
                )
        assert response.status_code == 422
        assert "every accessibility warning" in response.text

    async def test_the_rest_route_accepts_the_same_acknowledgements(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        settings = block_gate_settings(tmp_path)
        async with sqlite_shell(tmp_path, monkeypatch, settings=settings) as shell:
            async with shell.client() as client:
                created = await Seeded.create(shell, client)
                refused = await client.post(
                    f"{shell.base}/api/v1/documents/{created['document']['id']}/publications",
                    json={"version_id": created["head"]["id"]},
                    headers=shell.bearer,
                )
                accepted = await client.post(
                    f"{shell.base}/api/v1/documents/{created['document']['id']}/publications",
                    json={
                        "version_id": created["head"]["id"],
                        "acknowledgements": [
                            {"code": "table_no_header", "reason": "Header implied"},
                            {"code": "table_no_caption", "reason": "Named in prose"},
                        ],
                    },
                    headers=shell.bearer,
                )
        assert refused.status_code == 422
        assert refused.json()["error"]["code"] == "accessibility_gate"
        assert accepted.status_code == 201, accepted.text
        acknowledged = accepted.json()["accessibility"]["acknowledged"]
        assert set(acknowledged) == {"table_no_header", "table_no_caption"}


class TestCatalogues:
    def test_every_catalogued_interface_language_names_every_finding(self) -> None:
        for locale in SUPPORTED_LOCALES:
            if not (LOCALES / "web" / locale / "LC_MESSAGES" / "messages.po").exists():
                continue
            catalogue = translations("web", locale)
            for key in FINDING_KEYS:
                assert catalogue.gettext(key) != key, f"{locale} is missing {key}"

    def test_the_domain_catalogue_carries_the_two_gate_errors(self) -> None:
        for locale in SUPPORTED_LOCALES:
            if not (LOCALES / "domain" / locale / "LC_MESSAGES" / "messages.po").exists():
                continue
            catalogue = translations("domain", locale)
            for key in (
                "domain.accessibility.gate",
                "domain.accessibility.acknowledgement",
            ):
                assert catalogue.gettext(key) != key, f"{locale} is missing {key}"
