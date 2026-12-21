# src/rhosocial/cms/adapters/web/__init__.py
"""The CMS Web surface: browser identity, typed forms and Jinja pages."""

from .base import BrowserAuthenticator, BrowserIdentity, CsrfGuard, LoginRedirect, WebLinks
from .identity import AgentplaneBrowserIdentity, LocalBrowserIdentity

__all__ = [
    "AgentplaneBrowserIdentity",
    "BrowserAuthenticator",
    "BrowserIdentity",
    "CsrfGuard",
    "LocalBrowserIdentity",
    "LoginRedirect",
    "WebLinks",
]
