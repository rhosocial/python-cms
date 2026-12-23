# tests/test_s3_factory.py
"""The lazily built boto3 client uses gateway-compatible options.

No boto3 is needed: the module is faked, which is also what proves the import
stays lazy and the factory depends only on the documented protocol.
"""

from __future__ import annotations

import sys
import types

import pytest

from rhosocial.cms.media import MediaUnavailableError
from rhosocial.cms.media.s3 import S3ClientFactory, S3MediaSettings


class _Client:
    pass


def test_the_factory_configures_checksums_and_addressing(monkeypatch):
    captured: dict = {}

    boto3 = types.ModuleType("boto3")

    def client(service: str, **options):
        captured["service"] = service
        captured.update(options)
        return _Client()

    boto3.client = client

    botocore = types.ModuleType("botocore")
    config_module = types.ModuleType("botocore.config")

    class Config:
        def __init__(self, **kwargs) -> None:
            self.kwargs = kwargs

    config_module.Config = Config
    botocore.config = config_module

    monkeypatch.setitem(sys.modules, "boto3", boto3)
    monkeypatch.setitem(sys.modules, "botocore", botocore)
    monkeypatch.setitem(sys.modules, "botocore.config", config_module)

    settings = S3MediaSettings(
        bucket="bucket",
        endpoint_url="https://s3.example",
        addressing_style="path",
    )
    assert isinstance(S3ClientFactory.create(settings), _Client)
    assert captured["service"] == "s3"
    assert captured["endpoint_url"] == "https://s3.example"
    assert captured["config"].kwargs["s3"] == {"addressing_style": "path"}
    assert captured["config"].kwargs["signature_version"] == "s3v4"
    assert captured["config"].kwargs["request_checksum_calculation"] == "when_required"


def test_a_missing_boto3_is_a_typed_unavailable(monkeypatch):
    monkeypatch.setitem(sys.modules, "boto3", None)
    with pytest.raises(MediaUnavailableError):
        S3ClientFactory.create(S3MediaSettings(bucket="bucket"))
