"""HTTP client for acl-service RBAC/ABAC enforcement."""

from __future__ import annotations

from typing import Literal

import httpx
from fastapi import Request

from controlplane_api.config import settings


async def enforce_rbac_http(
    request: Request,
    *,
    sub: str,
    obj: str,
    act: str,
) -> bool:
    """POST /api/v1/acl/enforce. Unset ACL_SERVICE_URL is a deny."""
    base = (settings.acl_service_base_url or "").strip()
    if not base:
        return False
    url = base.rstrip("/") + "/api/v1/acl/enforce"
    async with httpx.AsyncClient() as client:
        r = await client.post(
            url,
            headers={
                "Authorization": request.headers.get("Authorization") or "",
                "X-Tenant-ID": request.headers.get("X-Tenant-ID") or "",
            },
            json={"model": "rbac", "sub": sub, "obj": obj, "act": act},
            timeout=15.0,
        )
        r.raise_for_status()
        data = r.json()
        return bool(data.get("allow"))


async def enforce_acl_http(
    request: Request,
    *,
    sub: str,
    obj: str,
    act: str,
    model: Literal["rbac", "abac"] = "rbac",
    extra: str | None = None,
) -> bool:
    """POST /api/v1/acl/enforce with optional ABAC ``extra`` (Casbin ``pol``). Unset URL is a deny."""
    base = (settings.acl_service_base_url or "").strip()
    if not base:
        return False
    if model == "abac" and extra is None:
        return False
    url = base.rstrip("/") + "/api/v1/acl/enforce"
    payload: dict = {"model": model, "sub": sub, "obj": obj, "act": act}
    if model == "abac":
        payload["extra"] = extra
    async with httpx.AsyncClient() as client:
        r = await client.post(
            url,
            headers={
                "Authorization": request.headers.get("Authorization") or "",
                "X-Tenant-ID": request.headers.get("X-Tenant-ID") or "",
            },
            json=payload,
            timeout=15.0,
        )
        r.raise_for_status()
        data = r.json()
        return bool(data.get("allow"))
