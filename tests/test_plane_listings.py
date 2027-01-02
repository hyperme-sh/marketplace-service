from uuid import uuid4

from fastapi.testclient import TestClient
from httpx import Response
import pytest
import respx


class Grant:
    async def request(self, *, audience, scopes, request_id, deadline, send):
        assert audience == "plane"
        assert scopes == frozenset({"plane.marketplace.listings"})
        assert request_id
        return await send("service-test", request_id)


@pytest.fixture
def owners(monkeypatch):
    for name, value in {
        "MARKETPLACE_LISTINGS_ONLY": "1", "PLANE_MARKETPLACE_TOKEN": "plane-test",
        "AUTH_SERVICE_URL": "http://auth", "ACL_SERVICE_URL": "http://acl",
        "HYPERMESH_PLANE_URL": "http://plane",
    }.items():
        monkeypatch.setenv(name, value)
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setattr("marketplace_service.listings.service_client", Grant)
    from marketplace_service.app import create_app
    tenant, seller, identifier = [str(uuid4()) for _ in range(3)]
    headers = {"Authorization": "Bearer user-test", "X-Tenant-ID": tenant,
               "Idempotency-Key": str(uuid4())}
    with respx.mock, TestClient(create_app(), headers=headers) as client:
        respx.get("http://auth/auth/me", headers={"Authorization": "Bearer user-test"}).mock(
            return_value=Response(200, json={"tenant_id": tenant, "sub": seller}))
        yield client, tenant, seller, identifier, headers


def headers_for_user(headers):
    return {key: headers[key] for key in ("Authorization", "X-Tenant-ID")}


PATH = "/api/v1/marketplace/listings"
BODY = {"title": "Startup listing", "listing_type": "config", "price_type": "free"}


def test_repeat_create_and_read(owners):
    from marketplace_service.domain.dtos import ListingCreateBody
    client, tenant, seller, identifier, headers = owners
    respx.post("http://acl/api/v1/acl/enforce", headers=headers_for_user(headers),
               json={"model": "rbac", "sub": "user:" + seller,
                     "obj": "/marketplace/listings", "act": "create"}).mock(
        return_value=Response(200, json={"allow": True}))
    url = f"http://plane/api/v1/hypermesh/internal/marketplace/{tenant}/listings"
    plane_headers = {"Authorization": "Bearer service-test", "X-Tenant-ID": tenant}
    facts = ListingCreateBody(**BODY).model_dump(mode="json")
    result = dict(facts, tenant_id=tenant, id=identifier, seller_id=seller)
    create = respx.post(url, headers=plane_headers, json={
        "seller_id": seller, "operation_id": headers["Idempotency-Key"], "listing": facts,
    }).mock(return_value=Response(201, json=result))
    for _ in range(2):
        response = client.post(PATH, json=BODY)
        assert response.status_code == 201 and response.json() == result
    assert create.call_count == 2
    respx.get(url + "/" + identifier, headers=plane_headers).mock(
        return_value=Response(200, json=result))
    assert client.get(PATH + "/" + identifier).json() == result
    respx.get(url, headers=plane_headers, params={"seller": seller}).mock(
        return_value=Response(200, json={"items": [result], "total": 1}))
    assert client.get(PATH + "?mine=true").json()["items"] == [result]


def test_foreign_header_rejected_before_plane(owners):
    client, _, _, identifier, _ = owners
    assert client.get(PATH + "/" + identifier,
                      headers={"X-Tenant-ID": str(uuid4())}).status_code == 403


def test_create_requires_explicit_authorization(owners):
    client, *_ = owners
    respx.post("http://acl/api/v1/acl/enforce").mock(
        return_value=Response(200, json={"allow": "false"}))
    assert client.post(PATH, json=BODY).status_code == 403


def test_missing_plane_binding_reports_setting(owners, monkeypatch):
    client, _, _, identifier, _ = owners
    from fastapi import HTTPException

    def missing():
        raise HTTPException(503, "Missing MARKETPLACE_PRIVATE_KEY")

    monkeypatch.setattr("marketplace_service.listings.service_client", missing)
    response = client.get(PATH + "/" + identifier)
    assert response.status_code == 503
    assert response.json() == {"detail": "Missing MARKETPLACE_PRIVATE_KEY"}


def test_plane_identity_outage(owners):
    client, tenant, _, identifier, _ = owners
    path = f"http://plane/api/v1/hypermesh/internal/marketplace/{tenant}/listings/{identifier}"
    respx.get(path).mock(return_value=Response(503))
    assert client.get(PATH + "/" + identifier).status_code == 503
