# tests/test_smoke.py
"""Smoke test: the package is importable and exposes a version.

No business code exists yet; this test only protects the skeleton from
breaking while the project is being set up.
"""

import rhosocial.cms


def test_package_exposes_version() -> None:
    assert rhosocial.cms.__version__ == "0.1.0"
