"""Unit tests for marketplace usage-record attach (no Docker)."""

from __future__ import annotations

import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import HTTPException

from auth_service.schemas import AuthMeResponse
from marketplace_service.domain.dtos import RecordListingUsageBody
from marketplace_service.interfaces.api import routes as routes_mod

ACTOR = uuid.UUID("11111111-1111-1111-1111-111111111111")
LISTING = uuid.UUID("aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa")
PURCHASE = uuid.UUID("bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb")
COMMIT = uuid.UUID("cccccccc-cccc-cccc-cccc-cccccccccccc")
USAGE = uuid.UUID("dddddddd-dddd-dddd-dddd-dddddddddddd")


def _me() -> AuthMeResponse:
    return AuthMeResponse(
        sub=str(ACTOR),
        email="buyer@a.test",
        tenant_id=uuid.uuid4(),
        roles=[],
        scopes=[],
    )


def _request() -> MagicMock:
    req = MagicMock()
    req.app.state.accounting = None
    req.headers = {"Authorization": "Bearer test", "X-Tenant-ID": str(uuid.uuid4())}
    return req


@pytest.mark.asyncio
async def test_record_usage_rejects_non_usage_listing(monkeypatch: pytest.MonkeyPatch):
    listing = SimpleNamespace(id=LISTING, price_type="subscription", listing_metadata={})
    lrepo = MagicMock()
    lrepo.get = AsyncMock(return_value=listing)
    monkeypatch.setattr(routes_mod, "SqlMarketplaceListingRepository", lambda _s: lrepo)
    with pytest.raises(HTTPException) as ei:
        await routes_mod.record_listing_usage(
            _request(),
            LISTING,
            RecordListingUsageBody(quantity=3, unit="tokens", identifier=USAGE),
            tenant_id=uuid.uuid4(),
            me=_me(),
            session=MagicMock(),
        )
    assert ei.value.status_code == 400
    assert "usage listings" in str(ei.value.detail).lower()


@pytest.mark.asyncio
async def test_record_usage_rejects_without_purchase(monkeypatch: pytest.MonkeyPatch):
    listing = SimpleNamespace(id=LISTING, price_type="usage", listing_metadata={})
    lrepo = MagicMock()
    lrepo.get = AsyncMock(return_value=listing)
    prepo = MagicMock()
    prepo.get_completed_for_buyer = AsyncMock(return_value=None)
    monkeypatch.setattr(routes_mod, "SqlMarketplaceListingRepository", lambda _s: lrepo)
    monkeypatch.setattr(routes_mod, "SqlMarketplacePurchaseRepository", lambda _s: prepo)
    with pytest.raises(HTTPException) as ei:
        await routes_mod.record_listing_usage(
            _request(),
            LISTING,
            RecordListingUsageBody(quantity=3, unit="tokens", identifier=USAGE),
            tenant_id=uuid.uuid4(),
            me=_me(),
            session=MagicMock(),
        )
    assert ei.value.status_code == 400
    assert "completed purchase" in str(ei.value.detail).lower()


@pytest.mark.asyncio
async def test_legacy_subscription_access_requires_current_entitlement(monkeypatch):
    listing=SimpleNamespace(id=LISTING,price_type='subscription',listing_metadata={})
    purchase=SimpleNamespace(id=PURCHASE,accounting_backend='legacy')
    monkeypatch.setattr(routes_mod,'SqlMarketplaceListingRepository',lambda s:SimpleNamespace(get=AsyncMock(return_value=listing)))
    monkeypatch.setattr(routes_mod,'SqlMarketplacePurchaseRepository',lambda s:SimpleNamespace(get_completed_for_buyer=AsyncMock(return_value=purchase)))
    monkeypatch.setattr(routes_mod,'enforce_rbac_http',AsyncMock(return_value=True))
    with pytest.raises(HTTPException) as denied:
        await routes_mod.listing_access(_request(),LISTING,tenant_id=uuid.uuid4(),me=_me(),session=MagicMock())
    assert denied.value.status_code==503

def test_usage_requires_an_idempotency_key_and_an_explicit_unit():
    from pydantic import ValidationError
    for payload in ({"quantity": 1, "unit": "tokens"}, {"quantity": 1, "identifier": USAGE}):
        with pytest.raises(ValidationError):
            RecordListingUsageBody(**payload)


@pytest.mark.asyncio
async def test_historical_free_purchase_keeps_access_without_a_quota_grant():
    listing = SimpleNamespace(id=LISTING, price_type="free")
    purchase = SimpleNamespace(id=PURCHASE, accounting_ref="legacy-purchase:" + str(PURCHASE))
    assert await routes_mod.historical_entitlement(None, purchase, listing, uuid.uuid4(), uuid.uuid4()) is None


@pytest.mark.asyncio
async def test_historical_purchase_requires_the_exact_scoped_reference():
    from time import time
    from controlplane_accounting import Scope

    tenant, buyer = uuid.uuid4(), uuid.uuid4()
    scope = Scope(str(tenant), str(buyer))
    resource = "listing:" + str(LISTING)
    purchase = SimpleNamespace(id=PURCHASE, accounting_ref="original-reference")
    listing = SimpleNamespace(id=LISTING, price_type="subscription")
    result = SimpleNamespace(scope=scope, resource=resource, allowed=True,
        entitlement_id=purchase.accounting_ref, expires_at=int(time()) + 300)
    backend = SimpleNamespace(capabilities=AsyncMock(return_value=SimpleNamespace(scope=scope, reference_entitlements=True)),
        entitlement=AsyncMock(return_value=result))
    owner = SimpleNamespace(resource=lambda _listing: resource, backend=backend)
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(accounting=owner)))
    assert await routes_mod.historical_entitlement(request, purchase, listing, tenant, buyer) is result
    backend.entitlement.assert_awaited_once_with(scope, resource, reference=purchase.accounting_ref)
    result.entitlement_id = "another-reservation"
    with pytest.raises(HTTPException) as denied:
        await routes_mod.historical_entitlement(request, purchase, listing, tenant, buyer)
    assert denied.value.status_code == 403
