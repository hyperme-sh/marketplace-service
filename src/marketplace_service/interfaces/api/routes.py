"""Marketplace listing and purchase HTTP API."""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Body, Depends, HTTPException, Query, Request, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from controlplane_api.event_types import LISTING_CREATED_V1
from marketplace_service.outbox import publish_in_session
from controlplane_api.config import settings
from api.infrastructure.persistence.db_session import get_db_session
from auth_service.schemas import AuthMeResponse
from controlplane_events.payloads import ListingCreatedEvent

from api.common.person_bind import can_checkout_from_me
from marketplace_service.deps import get_current_user, require_matched_tenant
from marketplace_service.domain.dtos import (
    ListingCreateBody,
    ListingListPage,
    ListingResponse,
    ListingUpdateBody,
    ListingUsageResponse,
    PurchaseListingBody,
    PurchaseResponse,
    RecordListingUsageBody,
)
from marketplace_service.infrastructure.acl_client import enforce_acl_http, enforce_rbac_http

from marketplace_service.infrastructure.persistence.repos import (
    SqlMarketplaceListingRepository,
    SqlMarketplacePurchaseRepository,
)

router = APIRouter(prefix="/marketplace", tags=["Marketplace"])

LISTING_TYPES = frozenset({"plugin", "agent", "config", "hardware"})
PRICE_TYPES = frozenset({"free", "one_time", "subscription", "usage"})
PAID_PRICE_TYPES = frozenset({"one_time", "subscription", "usage"})
OBJ_LISTINGS = "/marketplace/listings"


def _sub(me: AuthMeResponse) -> str:
    return f"user:{me.sub}"


def _actor_uuid(me: AuthMeResponse) -> uuid.UUID | None:
    try:
        return uuid.UUID(str(me.sub))
    except (ValueError, TypeError):
        return None


def _validate_pricing(body: ListingCreateBody) -> None:
    if body.listing_type not in LISTING_TYPES:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"listing_type must be one of {sorted(LISTING_TYPES)}",
        )
    if body.price_type not in PRICE_TYPES:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"price_type must be one of {sorted(PRICE_TYPES)}",
        )


def accounting_owner(request):
    owner = getattr(request.app.state, "accounting", None)
    if owner is None:
        raise HTTPException(503, "Accounting backend is unavailable")
    return owner


def historical_purchase(purchase):
    return getattr(purchase, "accounting_backend", None) in (None, "legacy")


async def historical_entitlement(request, purchase, listing, tenant_id, buyer):
    from controlplane_accounting import AccountingError, Scope
    from time import time

    reference = getattr(purchase, "accounting_ref", None)
    if listing.price_type == "free" and reference in (None, "legacy-purchase:" + str(purchase.id)):
        return None
    if not reference:
        raise HTTPException(503, "Purchase requires its original accounting reference")

    # Historical purchases belong to the authenticated actor. Never move that
    # reference into the current organization's quota scope on a retry.
    scope = Scope(str(tenant_id), str(buyer))
    owner = accounting_owner(request)
    resource = owner.resource(listing.id)
    try:
        capabilities = await owner.backend.capabilities(scope)
        if capabilities.scope != scope or not capabilities.reference_entitlements:
            raise HTTPException(503, "Accounting owner cannot verify a purchase reference")
        result = await owner.backend.entitlement(scope, resource, reference=reference)
    except AccountingError as exc:
        raise HTTPException(exc.status_code, "Accounting " + exc.code) from None
    if (result.scope != scope or result.resource != resource or not result.allowed
            or result.entitlement_id != reference or result.expires_at <= int(time())):
        raise HTTPException(403, "Original purchase entitlement is unavailable")
    return result


async def restricted_access(request, listing, me):
    required = getattr(listing, 'required_attribute', None)
    if required is None and (listing.listing_metadata or {}).get('requires_military'):
        required = 'military'
    if required and not await enforce_acl_http(request, sub=_sub(me), obj='/marketplace/restricted',
            act='purchase', model='abac', extra=required):
        raise HTTPException(403, 'Required listing attribute denied')


def _to_response(row) -> ListingResponse:
    return ListingResponse(
        id=row.id,
        tenant_id=row.tenant_id,
        seller_id=row.seller_id,
        title=row.title,
        description=row.description,
        listing_type=row.listing_type,
        price_type=row.price_type,
        price_amount=row.price_amount,
        metadata=row.listing_metadata or {},
        is_public=row.is_public,
        required_attribute=getattr(row,"required_attribute",None),
        accounting_quantity=getattr(row,"accounting_quantity",None),
    )


@router.post(
    "/listings",
    response_model=ListingResponse,
    status_code=status.HTTP_201_CREATED,
    openapi_extra={"security": [{"BearerAuth": []}]},
)
async def create_listing(
    request: Request,
    body: ListingCreateBody,
    tenant_id: uuid.UUID = Depends(require_matched_tenant),
    me: AuthMeResponse = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
):
    _validate_pricing(body)
    actor = _actor_uuid(me)
    if actor is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid subject in token",
        )
    if not await enforce_rbac_http(
        request,
        sub=_sub(me),
        obj=OBJ_LISTINGS,
        act="create",
    ):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="ACL denied")

    repo = SqlMarketplaceListingRepository(session)
    row = await repo.create(tenant_id, actor, body)
    await publish_in_session(session, business_id=row.id,
        tenant_id=tenant_id,
        event_type=LISTING_CREATED_V1,
        payload=ListingCreatedEvent(
            listing_id=row.id,
            tenant_id=tenant_id,
            seller_id=row.seller_id,
            title=row.title,
            type=row.listing_type,
        ).to_envelope_payload(),
    )
    return _to_response(row)


@router.get(
    "/listings",
    response_model=ListingListPage,
    openapi_extra={"security": [{"BearerAuth": []}]},
)
async def list_listings(
    tenant_id: uuid.UUID = Depends(require_matched_tenant),
    me: AuthMeResponse = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
    public_only: bool = Query(False),
    listing_type: str | None = Query(
        None,
        description="Filter by listing type (plugin, agent, config, hardware)",
    ),
    mine: bool = Query(
        False,
        description="If true, only listings sold by the current user",
    ),
    limit: int = Query(50, ge=1, le=500, description="Page size"),
    offset: int = Query(0, ge=0, description="Offset for pagination"),
):
    if listing_type is not None and listing_type not in LISTING_TYPES:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"listing_type must be one of {sorted(LISTING_TYPES)}",
        )
    actor = _actor_uuid(me)
    seller_id_eq = actor if mine else None
    if mine and seller_id_eq is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid subject in token",
        )
    repo = SqlMarketplaceListingRepository(session)
    rows, total = await repo.list_for_tenant(
        tenant_id,
        public_only=public_only,
        listing_type=listing_type,
        seller_id_eq=seller_id_eq,
        limit=limit,
        offset=offset,
    )
    return ListingListPage(
        items=[_to_response(r) for r in rows],
        total=total,
        limit=limit,
        offset=offset,
    )


@router.get(
    "/listings/{listing_id}",
    response_model=ListingResponse,
    openapi_extra={"security": [{"BearerAuth": []}]},
)
async def get_listing(
    listing_id: uuid.UUID,
    tenant_id: uuid.UUID = Depends(require_matched_tenant),
    _me: AuthMeResponse = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
):
    repo = SqlMarketplaceListingRepository(session)
    row = await repo.get(tenant_id, listing_id)
    if row is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Listing not found")
    return _to_response(row)


@router.patch(
    "/listings/{listing_id}",
    response_model=ListingResponse,
    openapi_extra={"security": [{"BearerAuth": []}]},
)
async def update_listing(
    request: Request,
    listing_id: uuid.UUID,
    body: ListingUpdateBody,
    tenant_id: uuid.UUID = Depends(require_matched_tenant),
    me: AuthMeResponse = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
):
    actor = _actor_uuid(me)
    if actor is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid subject in token",
        )
    repo = SqlMarketplaceListingRepository(session)
    row = await repo.get(tenant_id, listing_id)
    if row is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Listing not found")
    if row.seller_id != actor:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Not the seller")
    if not await enforce_acl_http(
        request,
        sub=_sub(me),
        obj=OBJ_LISTINGS,
        act="update",
        model="abac",
        extra=str(row.seller_id),
    ):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="ACL denied")
    updated = await repo.update(tenant_id, listing_id, body)
    assert updated is not None
    return _to_response(updated)


@router.delete(
    "/listings/{listing_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    openapi_extra={"security": [{"BearerAuth": []}]},
)
async def delete_listing(
    request: Request,
    listing_id: uuid.UUID,
    tenant_id: uuid.UUID = Depends(require_matched_tenant),
    me: AuthMeResponse = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
):
    actor = _actor_uuid(me)
    if actor is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid subject in token",
        )
    repo = SqlMarketplaceListingRepository(session)
    row = await repo.get(tenant_id, listing_id)
    if row is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Listing not found")
    if row.seller_id != actor:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Not the seller")
    if not await enforce_acl_http(
        request,
        sub=_sub(me),
        obj=OBJ_LISTINGS,
        act="delete",
        model="abac",
        extra=str(row.seller_id),
    ):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="ACL denied")
    await repo.delete(tenant_id, listing_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post(
    "/listings/{listing_id}/purchase",
    response_model=PurchaseResponse,
    status_code=status.HTTP_201_CREATED,
    openapi_extra={"security": [{"BearerAuth": []}]},
)
async def purchase_listing(
    request: Request,
    listing_id: uuid.UUID,
    tenant_id: uuid.UUID = Depends(require_matched_tenant),
    me: AuthMeResponse = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
    body: PurchaseListingBody = Body(),
):
    buyer = _actor_uuid(me)
    if buyer is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid subject in token",
        )
    lrepo = SqlMarketplaceListingRepository(session)
    listing = await lrepo.get(tenant_id, listing_id)
    if listing is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Listing not found")

    if not await enforce_rbac_http(
        request,
        sub=_sub(me),
        obj=OBJ_LISTINGS,
        act="purchase",
    ):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="ACL denied")

    if listing.price_type in PAID_PRICE_TYPES and not can_checkout_from_me(me.roles, me.groups):
        raise HTTPException(403, 'can_checkout required')
    await restricted_access(request, listing, me)
    from marketplace_service.neutral_routes import buy
    previous = await SqlMarketplacePurchaseRepository(session).get_completed_for_buyer(tenant_id, listing_id, buyer)
    if previous is not None and historical_purchase(previous):
        await historical_entitlement(request, previous, listing, tenant_id, buyer)
        quantity = getattr(previous, "accounting_quantity", None)
        if body.quantity is not None and body.quantity.model_dump() != quantity:
            raise HTTPException(409, "Quantity differs from the original purchase")
        return PurchaseResponse(id=previous.id, listing_id=listing_id, tenant_id=tenant_id,
            buyer_id=buyer, status="completed", license_key=previous.license_key,
            accounting_ref=getattr(previous, "accounting_ref", None), quantity=quantity)
    owner = await scoped_accounting_owner(accounting_owner(request), request, tenant_id, buyer, listing_id)
    return await buy(owner, listing, body, tenant_id, buyer, session)


@router.post(
    "/listings/{listing_id}/usage",
    response_model=ListingUsageResponse,
    status_code=status.HTTP_201_CREATED,
    openapi_extra={"security": [{"BearerAuth": []}]},
)
async def record_listing_usage(
    request: Request,
    listing_id: uuid.UUID,
    body: RecordListingUsageBody,
    tenant_id: uuid.UUID = Depends(require_matched_tenant),
    me: AuthMeResponse = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
):
    """Record usage against a purchased usage listing.

    Retains the original purchase owner and its scoped commitment.
    """
    buyer = _actor_uuid(me)
    if buyer is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid subject in token",
        )
    lrepo = SqlMarketplaceListingRepository(session)
    listing = await lrepo.get(tenant_id, listing_id)
    if listing is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Listing not found")
    if listing.price_type != "usage":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Usage records apply only to usage listings",
        )
    await restricted_access(request, listing, me)
    prepo = SqlMarketplacePurchaseRepository(session)
    purchase = await prepo.get_completed_for_buyer(tenant_id, listing_id, buyer)
    if purchase is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="No completed purchase for this usage listing",
        )
    from marketplace_service.neutral_routes import record_usage
    if historical_purchase(purchase):
        from controlplane_accounting import AccountingError, Mutation, Quantity, Scope
        entitlement = await historical_entitlement(request, purchase, listing, tenant_id, buyer)
        if entitlement.quantity is None or entitlement.quantity.unit != body.unit:
            raise HTTPException(409, "Usage unit differs from the original purchase")
        scope = Scope(str(tenant_id), str(buyer))
        owner = accounting_owner(request)
        quantity = Quantity(body.quantity, body.unit)
        try:
            usage = await owner.backend.record_usage(Mutation(scope, "listing-usage." + str(body.identifier)),
                "listing.usage", owner.resource(listing_id), quantity)
        except AccountingError as exc:
            raise HTTPException(exc.status_code, "Accounting " + exc.code) from None
        if usage.scope != scope or usage.resource != owner.resource(listing_id) or usage.quantity != quantity:
            raise HTTPException(502, "Accounting owner returned mismatched usage")
        return ListingUsageResponse(listing_id=listing_id, purchase_id=purchase.id,
            accounting_ref=usage.usage_id, status="recorded", quantity=quantity.amount, identifier=body.identifier)
    owner = await scoped_accounting_owner(accounting_owner(request), request, tenant_id, buyer, listing_id)
    return await record_usage(owner, listing, body, tenant_id, buyer)


@router.get('/listings/{listing_id}/access')
async def listing_access(request:Request, listing_id:uuid.UUID,
        tenant_id:uuid.UUID=Depends(require_matched_tenant), me:AuthMeResponse=Depends(get_current_user),
        session:AsyncSession=Depends(get_db_session)):
    buyer=_actor_uuid(me)
    if buyer is None:raise HTTPException(400,'Invalid subject in token')
    listing=await SqlMarketplaceListingRepository(session).get(tenant_id,listing_id)
    if listing is None:raise HTTPException(404,'Listing not found')
    if not await enforce_rbac_http(request,sub=_sub(me),obj=OBJ_LISTINGS,act='purchase'):
        raise HTTPException(403,'ACL denied')
    await restricted_access(request,listing,me)
    purchase=await SqlMarketplacePurchaseRepository(session).get_completed_for_buyer(tenant_id,listing_id,buyer)
    if purchase is None:raise HTTPException(403,'No purchase for this buyer and listing')
    if historical_purchase(purchase):
        entitlement = await historical_entitlement(request, purchase, listing, tenant_id, buyer)
        return {"allowed": True, "purchase_id": str(purchase.id),
                "accounting_ref": getattr(purchase, "accounting_ref", None),
                "expires_at": entitlement.expires_at if entitlement else None}
    owner = accounting_owner(request)
    from controlplane_accounting import Scope,AccountingError
    owner=await scoped_accounting_owner(owner,request,tenant_id,buyer,listing_id)
    try:row=await owner.authorize(Scope(str(tenant_id),str(buyer)),listing_id)
    except AccountingError as exc:raise HTTPException(exc.status_code,'Accounting '+exc.code) from None
    return {'allowed':True,'purchase_id':row['purchase_id'],'accounting_ref':row['accounting_ref'],'expires_at':row['expires_at']}


async def scoped_accounting_owner(owner, request, tenant_id, buyer, listing_id):
    from controlplane_accounting import AccountingError, Scope
    from marketplace_service.accounting_runtime import bind_organization
    try:
        return await bind_organization(owner,request,Scope(str(tenant_id),str(buyer)),listing_id)
    except AccountingError as exc:
        raise HTTPException(exc.status_code,'Accounting '+exc.code) from None
