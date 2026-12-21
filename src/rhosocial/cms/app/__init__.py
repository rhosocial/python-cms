# src/rhosocial/cms/app/__init__.py
"""Application assembly: one agentplane application per protocol surface."""

from .application import CmsApplications, UnsupportedSurfaceError

__all__ = ["CmsApplications", "UnsupportedSurfaceError"]
