"""Unset ACL_SERVICE_URL must deny, not skip enforcement."""

from __future__ import annotations

import pytest
from starlette.requests import Request

from api.core import config as api_config
from marketplace_service.infrastructure.acl_client import enforce_acl_http, enforce_rbac_http


def _request() -> Request:
    return Request({"type": "http", "asgi": {"spec_version": "2.3", "version": "3.0"}, "http_version": "1.1", "method": "GET", "scheme": "http", "path": "/", "raw_path": b"/", "query_string": b"", "headers": [], "client": ("test", 0), "server": ("test", 80)})


@pytest.mark.asyncio
async def test_unset_acl_url_denies_rbac(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(api_config.settings, "acl_service_base_url", None)
    assert await enforce_rbac_http(_request(), sub="user:x", obj="/marketplace/listings", act="create") is False


@pytest.mark.asyncio
async def test_unset_acl_url_denies_abac(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(api_config.settings, "acl_service_base_url", None)
    assert (
        await enforce_acl_http(
            _request(),
            sub="user:x",
            obj="/marketplace/listings/1",
            act="update",
            model="abac",
            extra="seller",
        )
        is False
    )


@pytest.mark.asyncio
async def test_blank_acl_url_denies(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(api_config.settings, "acl_service_base_url", "  ")
    assert await enforce_rbac_http(_request(), sub="user:x", obj="o", act="read") is False
