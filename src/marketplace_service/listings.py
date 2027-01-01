"""Plane-backed listing API. Authentication and ACL remain owner HTTP calls."""
import asyncio
import os
from typing import Literal
from uuid import UUID, uuid4

import httpx
from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request
from pydantic import BaseModel, ValidationError

from marketplace_service.domain.dtos import ListingCreateBody, ListingListPage, ListingResponse


class Actor(BaseModel):
    sub: UUID
    tenant_id: UUID


def setting(name):
    value = os.getenv(name, "").strip()
    if not value:
        raise HTTPException(503, f"Missing {name}")
    return value


async def call(service, method, path, headers, **kwargs):
    base = setting(service).rstrip("/")
    try:
        async with httpx.AsyncClient(timeout=15, trust_env=False) as client:
            if service == "HYPERMESH_PLANE_URL":
                async def send(token, request_id):
                    return await client.request(
                        method, base + path, headers={**headers, "Authorization": "Bearer " + token,
                                                       "X-Request-ID": request_id}, **kwargs,
                    )

                response = await service_client().request(
                    audience="plane", scopes=frozenset({"plane.marketplace.listings"}),
                    request_id=kwargs.get("json", {}).get("operation_id") or str(uuid4()),
                    deadline=asyncio.get_running_loop().time() + 15, send=send,
                )
            else:
                response = await client.request(method, base + path, headers=headers, **kwargs)
            if service == "HYPERMESH_PLANE_URL" and response.status_code == 503:
                raise HTTPException(503, "Listing service unavailable")
            if response.status_code in (400, 401, 403, 404, 409, 422):
                raise HTTPException(response.status_code, "Owner rejected request")
            response.raise_for_status()
            data = response.json()
            if not isinstance(data, dict):
                raise ValueError
            return data
    except (httpx.HTTPError, ValueError):
        raise HTTPException(502, "Owner unavailable") from None


def user_headers(request):
    return {"Authorization": request.headers["authorization"],
            "X-Tenant-ID": request.headers["x-tenant-id"]}


async def person(request: Request):
    if len(request.headers.getlist("authorization")) != 1:
        raise HTTPException(401, "One bearer required")
    if len(request.headers.getlist("x-tenant-id")) != 1:
        raise HTTPException(400, "One tenant required")
    try:
        tenant = UUID(request.headers["x-tenant-id"])
    except ValueError:
        raise HTTPException(400, "Invalid tenant") from None
    identity = await call("AUTH_SERVICE_URL", "GET", "/auth/me", user_headers(request))
    try:
        actor = Actor.model_validate(identity)
    except ValidationError:
        raise HTTPException(403, "Tenant-scoped person required") from None
    if not actor.sub.int or not tenant.int or actor.tenant_id != tenant:
        raise HTTPException(403, "Tenant mismatch")
    return actor


async def plane(actor, method, path="", **kwargs):
    return await call(
        "HYPERMESH_PLANE_URL", method,
        f"/api/v1/hypermesh/internal/marketplace/{actor.tenant_id}/listings{path}",
        {"X-Tenant-ID": str(actor.tenant_id)}, **kwargs,
    )


def checked(data, actor):
    try:
        item = ListingResponse.model_validate(data)
    except ValidationError:
        raise HTTPException(502, "Invalid listing") from None
    if item.tenant_id != actor.tenant_id or not item.id.int:
        raise HTTPException(502, "Listing scope mismatch")
    return item


def create_app():
    app = FastAPI(title="Marketplace listings")
    prefix = "/api/v1/marketplace/listings"

    @app.get("/api/v1/health")
    async def health():
        return {"status": "ok"}

    @app.post(prefix, status_code=201)
    async def create(request: Request, body: ListingCreateBody,
                     idempotency_key: UUID | None = Header(None),
                     actor: Actor = Depends(person)) -> ListingResponse:
        if len(request.headers.getlist("idempotency-key")) > 1:
            raise HTTPException(400, "Ambiguous operation")
        if body.listing_type not in {"plugin", "agent", "config", "hardware"} or (
            body.price_type not in {"free", "one_time", "subscription", "usage"}
        ):
            raise HTTPException(400, "Invalid listing or price type")
        decision = await call("ACL_SERVICE_URL", "POST", "/api/v1/acl/enforce",
                              user_headers(request), json={
                                  "model": "rbac", "sub": f"user:{actor.sub}",
                                  "obj": "/marketplace/listings", "act": "create",
                              })
        if decision.get("allow") is not True:
            raise HTTPException(403, "ACL denied")
        facts = body.model_dump(mode="json")
        data = await plane(actor, "POST", json={
            "operation_id": str(idempotency_key or uuid4()),
            "seller_id": str(actor.sub), "listing": facts,
        })
        item = checked(data, actor)
        if item.seller_id != actor.sub or item.model_dump(
            mode="json", exclude={"tenant_id", "seller_id", "id"}
        ) != facts:
            raise HTTPException(502, "Created listing differs")
        return item

    @app.get(prefix + "/{listing_id}")
    async def get(listing_id: UUID, actor: Actor = Depends(person)) -> ListingResponse:
        item = checked(await plane(actor, "GET", f"/{listing_id}"), actor)
        if item.id != listing_id:
            raise HTTPException(502, "Listing identity mismatch")
        return item

    @app.get(prefix)
    async def browse(actor: Actor = Depends(person), public_only: bool = False,
                     listing_type: Literal["plugin", "agent", "config", "hardware"] | None = None,
                     mine: bool = False, limit: int = Query(50, ge=1, le=500),
                     offset: int = Query(0, ge=0)) -> ListingListPage:
        params = {"limit": limit, "offset": offset, "public_only": public_only}
        if mine:
            params["seller"] = str(actor.sub)
        if listing_type:
            params["listing_type"] = listing_type
        data = await plane(actor, "GET", params=params)
        try:
            page = ListingListPage(items=data["items"], total=data["total"],
                                   limit=limit, offset=offset)
        except (KeyError, ValidationError):
            raise HTTPException(502, "Invalid listing page") from None
        for item in page.items:
            if (item.tenant_id != actor.tenant_id or (mine and item.seller_id != actor.sub)
                    or (public_only and not item.is_public)
                    or (listing_type and listing_type != item.listing_type)):
                raise HTTPException(502, "Listing page scope mismatch")
        return page

    return app


def service_client():
    try:
        from controlplane_identity.security.service_tokens import configured_client
    except ImportError:
        from fastapi import HTTPException
        raise HTTPException(503, "Service token client unavailable") from None
    return configured_client("svc-marketplace", "MARKETPLACE_PRIVATE_KEY")
