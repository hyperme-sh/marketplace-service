"""P0-D F: paid marketplace purchase requires can_checkout."""

from __future__ import annotations

import uuid
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import HTTPException

from auth_service.schemas import AuthMeResponse
from marketplace_service.interfaces.api import routes as routes_mod
from marketplace_service.domain.dtos import PurchaseListingBody


def _host_me() -> AuthMeResponse:
    return AuthMeResponse(
        sub="11111111-1111-1111-1111-111111111111",
        email="host@example.com",
        tenant_id=uuid.uuid4(),
        roles=["host"],
        groups=["host"],
        scopes=[],
    )


@pytest.mark.asyncio
async def test_paid_purchase_requires_can_checkout(monkeypatch: pytest.MonkeyPatch):
    listing_id = uuid.uuid4()
    listing = MagicMock()
    listing.price_type = "one_time"
    listing.price_amount = 100
    listing.id = listing_id
    listing.listing_metadata = {}

    repo = MagicMock()
    repo.get = AsyncMock(return_value=listing)
    monkeypatch.setattr(
        routes_mod,
        "SqlMarketplaceListingRepository",
        lambda _session: repo,
    )
    monkeypatch.setattr(routes_mod, "enforce_rbac_http", AsyncMock(return_value=True))

    with pytest.raises(HTTPException) as ei:
        await routes_mod.purchase_listing(
            request=MagicMock(),
            listing_id=listing_id,
            tenant_id=uuid.uuid4(),
            me=_host_me(),
            session=MagicMock(),
            body=PurchaseListingBody(),
        )
    assert ei.value.status_code == 403
    assert ei.value.detail == "can_checkout required"
