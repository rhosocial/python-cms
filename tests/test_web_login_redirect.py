# tests/test_web_login_redirect.py
"""Where an anonymous browser is sent, and what it is sent back to.

The CMS and the identity app may share an origin (a proxied deployment) or
live on separate origins (a CMS host and an identity host on different
ports). A relative ``next`` only means something on the origin that reads it,
so the cross-origin case must carry the CMS's own address.
"""

from __future__ import annotations

from urllib.parse import parse_qs, urlsplit

from rhosocial.cms.adapters.web.base import LoginRedirect

CMS_ORIGIN = "https://cms.example:8105/"
IDENTITY_ORIGIN = "https://cms.example:8081/"


def test_same_origin_keeps_next_a_path() -> None:
    redirect = LoginRedirect("/auth/login")
    location = redirect.location("/edit/42?mode=raw", origin=CMS_ORIGIN)
    assert location.startswith("/auth/login?")
    assert parse_qs(urlsplit(location).query)["next"] == ["/edit/42?mode=raw"]


def test_other_origin_sends_an_absolute_next() -> None:
    redirect = LoginRedirect(f"{IDENTITY_ORIGIN}auth/login")
    location = redirect.location("/edit/42", origin=CMS_ORIGIN)
    assert location.startswith(f"{IDENTITY_ORIGIN}auth/login?")
    assert parse_qs(urlsplit(location).query)["next"] == ["https://cms.example:8105/edit/42"]


def test_other_port_counts_as_another_origin() -> None:
    redirect = LoginRedirect(f"{IDENTITY_ORIGIN}auth/login")
    location = redirect.location("/", origin=CMS_ORIGIN)
    assert parse_qs(urlsplit(location).query)["next"] == ["https://cms.example:8105/"]


def test_absolute_login_url_on_the_same_origin_keeps_a_path() -> None:
    redirect = LoginRedirect(f"{CMS_ORIGIN}auth/login")
    location = redirect.location("/tags", origin=CMS_ORIGIN)
    assert parse_qs(urlsplit(location).query)["next"] == ["/tags"]


def test_without_an_origin_the_path_is_unchanged() -> None:
    redirect = LoginRedirect(f"{IDENTITY_ORIGIN}auth/login")
    location = redirect.location("/edit/42")
    assert parse_qs(urlsplit(location).query)["next"] == ["/edit/42"]
